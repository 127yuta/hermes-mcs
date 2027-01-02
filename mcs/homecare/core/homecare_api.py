"""The core's JSON routes under api/hc/: reads, and writes that need an actor and a version.

Module routes will live under api/hc/<module>/ and reach core records only through the core's functions.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import functools
import hashlib
from itertools import islice
import json
import sqlite3
import time

import homecare_auth
import homecare_partners
import homecare_sheet_issues
import homecare_round_outcomes
import homecare_absence_proposals
import homecare_cover_proposals
import homecare_sites
import homecare_route_table
import homecare_assignment_proposals
import homecare_monthly_review
import homecare_office_board
import homecare_notice_drafts
import homecare_online_meetings
import homecare_reply_drafts
import homecare_locations
import homecare_registry
import patient_channels
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_carryovers as carryovers
import homecare_visit_history as visit_history
import homecare_visit_batches
import homecare_write_requests
import homecare_route as route
import homecare_route_candidates
import homecare_routes_extensions
import homecare_route_suggestions
import homecare_visit_map
import homecare_team as team
import homecare_followups
import homecare_absence_suggestions as absence_suggestions
import homecare_absences
import homecare_facilities
import homecare_rounds
import homecare_schedule
import homecare_outputs
import homecare_scope
from homecare_scope import empty_list as _empty_list, no_items as _no_items
import homecare_sendable
import homecare_sheet
import homecare_trial
from homecare_settings import launch_level
import homecare_mcs_context
import homecare_mcs_import
import homecare_identities
import homecare_inference_runs as inference_runs
import homecare_keypersons
import homecare_conditions
import homecare_profile_fields
import homecare_profiles
import homecare_notices
import homecare_files
import homecare_settings
import homecare_history
import homecare_participation
import homecare_visits as visits
from homecare_document_contract import ContractError
from homecare_records import record_id as _id
from homecare_store import read_snapshot, transaction
from mcs_util import payload_hash, positive

# Route handlers' dependencies, hoisted to module level; none of these modules imports this api.
import datetime
import homecare_availability
import homecare_duty
import homecare_external_ids
import homecare_imports
import homecare_referrals
import homecare_building_counts
import homecare_disasters
import homecare_meeting_inquiries
import homecare_shifts
import homecare_check_results
import homecare_checks
import homecare_contacts
import homecare_contact_topics
import homecare_devices
import homecare_audio
import homecare_audio_routes as audio_routes
import homecare_document_routes as document_routes
import homecare_duties
import homecare_external_visits as external
import homecare_handovers
import homecare_meetings as meetings
import homecare_memos
import homecare_messages
import homecare_monthly
import homecare_notifications
import homecare_organizations
import homecare_passkeys
import homecare_professionals
import homecare_post_suggestions as post_suggestions
import homecare_preferences
import homecare_proposals as proposals
import homecare_recipient_schedules
import homecare_report_favorites
import homecare_series
import homecare_sessions
import homecare_stats
import homecare_suggestions as suggestions
import homecare_tags
import homecare_tasks
import homecare_urgent

# Fixed, non-clinical codes the browser may see; a module declares its own in ``Module.errors`` (#1025).
ERRORS = frozenset({"check_required", "version_conflict", "offboarding_changed", "already_linked", "not_linked", "already_assigned", "actor_required",
                    "visit_warnings_changed", "not_available", "duty_overlap",
                    "admin_required", "not_qualified", "role_not_allowed", "still_assigned", "team_changed", "visit_not_qualified", "invalid_fields", "not_found", "visit_cancelled",
                    "project_not_allowed", "patient_not_linked", "patient_link_ambiguous", "route_unavailable", "route_failed",
                    "route_busy", "route_timeout", "route_plan_expired", "urgent_already_booked", "payload_too_large",
                    "too_many_stops", "bad_request", "bad_scope", "already_resident", "already_absent", "round_not_planned", "round_has_done_visits", "round_under_way",
                    "round_already_planned", "round_has_no_visits", "unit_in_use", "facility_in_use",
                    "output_unknown", "output_unencodable", "keyperson_required", "too_many_keypersons", "allergy_rows_exist",
                    "batch_stale", "batch_already_reverted", "batch_revert_not_allowed",
                    "batch_nothing_to_revert", "identity_already_linked", "event_crosses_midnight", "bad_format", "file_too_large", "pdf_document_only", "too_many_files", "file_missing", "disk_full", "upload_floor_invalid", "replaces_withdrawn", "unknown_setting", "module_disabled", "resident_required", "reason_required", "already_ended",
                    # Documents: state conflicts, what the save and the confirmation refuse, then purpose and evidence.
                    # An item name the kind does not declare comes only from a broken client and stays ``bad_request``.
                    "document_not_editable", "generation_running", "not_correcting", "already_provided", "output_already_recorded",
                    "document_incomplete", "locked_item", "item_not_allowed", "invalid_instance", "document_too_large",
                    "invalid_binding", "version_altered", "drafter_unavailable", "recipient_required",
                    "unknown_visit", "visit_other_patient", "visit_outside_period", "unknown_recipient",
                    "inactive_recipient", "unlinked_recipient", "invalid_period",
                    "evidence_corrected", "evidence_missing", "evidence_other_patient", "evidence_outside_period",
                    "unknown_evidence_source", "unknown_actor",
                    "link_changed", "visit_changed", "selection_changed", "adaptation_changed", "session_closed", "session_expired", "invalid_generation",
                    "already_reversed", "not_reversible", "period_too_long", "overlapping_period", "already_confirmed", "not_confirmed",
                    "already_decided", "no_open_absence", "organization_inactive", "stale_client", "auth_required",
                    # 録音（#1421）: 同意・断り・設定で録れない、片の順序の乱れ、長さの上限、同じ端末で別の訪問を録音中。
                    "audio_not_allowed", "audio_out_of_order", "audio_too_long", "audio_busy", "transcription_needs_diarization",
                    "transcription_config_unusable"})

MAX_CHECK_DAYS = 93  # 予定チェックの期間の上限（日）: 3か月


def _module_errors(route):
    """Mark a refusal whose code an enabled module declares, so ``error_body`` shows it like a core code."""
    @functools.wraps(route)
    def answer(*args, registry, **kwargs):
        try:
            return route(*args, registry=registry, **kwargs)
        except ValueError as exc:
            if str(exc) in registry.errors:
                exc.module_error = True
            raise
    return answer


@_module_errors
def read(db, route, params, *, registry, mcs_patients=_empty_list, identity_candidates=_empty_list,
         followup_items=_no_items, mcs_activity=_empty_list, allowed=None, due_snoozes=None,
         professional_posts=None, sheet_reader=None, map_downloads=None, inference_runs=None,
         actor_context=None, care_events=None):
    """GET api/hc/<route> from one ledger snapshot; ``mcs_patients`` lists the MCS rooms inside the launch scope,
    ``mcs_activity(project_ids=...)`` the metadata-only recent posting counts of the rooms the read uses, and
    ``followup_items(ids)`` the follow-up item ids inside it. ``actor_context`` is the caller's sign-in as the server
    derived it (the same as a write's), for the reads that answer what this caller may do."""
    def visible_rooms():
        rooms = mcs_patients()
        return rooms if allowed is None else [row for row in rooms if row["project_id"] in allowed]

    spec = READS.get(route)
    if route == "file":
        homecare_scope.require_read_level(db, registry, spec, actor_context)
        # Serving writes the view record first; a file whose view cannot be recorded is never returned.
        viewer = params.get("actor")
        file_id = _id(params.get("id"))
        row, content = homecare_files.serve(db, file_id, actor=int(viewer) if viewer else None, allowed=allowed)
        return homecare_outputs.OutputPayload(content, homecare_files.MIMES[row["format"]],
                                     (("Content-Disposition", f"inline; filename=\"file.{row['format']}\""),))
    if route == "audio-clip":
        homecare_scope.require_read_level(db, registry, spec, actor_context)
        # Hearing writes the listen record first, as serving a file does; sound whose listen cannot be recorded is
        # never returned. The handler opens its own snapshot and transaction.
        links.require_params_in_scope(db, allowed, params)
        ctx = homecare_registry.context(registry=registry, allowed=allowed, actor_context=actor_context)
        return spec["handler"](db, params, ctx)
    if spec is not None:
        return homecare_scope.read_core(
            spec, db, params, registry=registry, allowed=allowed, actor_context=actor_context,
            mcs_patients=visible_rooms, identity_candidates=identity_candidates, followup_items=followup_items,
            mcs_activity=mcs_activity, due_snoozes=due_snoozes, professional_posts=professional_posts,
            sheet_reader=sheet_reader, map_downloads=map_downloads, inference_runs=inference_runs, care_events=care_events)
    module, _, sub_route = route.partition("/")
    if not sub_route:
        raise ValueError("bad_request")
    routes = homecare_registry.module_routes(registry.module(module).api)
    homecare_scope.require_read_level(db, registry, (routes.reads or {}).get(sub_route), actor_context)
    with read_snapshot(db):
        return homecare_scope.read_module(routes, db, sub_route, params, registry=registry,
                                          mcs_patients=visible_rooms, allowed=allowed,
                                          actor_context=actor_context, care_events=care_events)


def _require_office_wide(ctx):
    """Only a launch that can read the whole office may confirm an office-wide result."""
    if ctx.allowed is not None:
        raise ValueError("project_not_allowed")


def _read_stats(db, params, ctx):
    _require_office_wide(ctx)
    day = params.get("day") or None
    return homecare_stats.overview(db, ctx.registry, today=day)


# ---- read route handlers: one function per route, gathered in READS below (#933) ----

def _read_settings(db, params, ctx):
    return {**homecare_settings.read(db, ctx.registry, module=params.get("module") or None), **_visit_default(db)}


def _visit_default(db):
    """The office's minutes for visits without their own. Absent while unset: the browser shows the provisional guide."""
    rules = homecare_schedule.VisitRules(db)
    facility = None not in rules.facility
    if not facility and rules.default.source == "provisional":
        return {}
    return {"visit_default": {**rules.default.public(), "facility": facility}}


def _read_map_status(db, params, ctx):
    if ctx.map_downloads is None:
        raise ValueError("route_unavailable")
    return ctx.map_downloads.status(db, _id(params.get("actor")), ctx.allowed, before=_opt_int(params, "before"))


def _read_settings_history(db, params, ctx):
    actor = _id(params.get("actor")) if params.get("actor") not in (None, "") else None
    records.require_actor(db, actor, admin=True)
    limit = _opt_int(params, "limit") or 50
    offset = 0 if params.get("offset") in (None, "") else records.page_offset(params)
    if limit > 100:
        raise ValueError("bad_request")
    return homecare_settings.history(db, ctx.registry, limit=limit, offset=offset)


def _read_recipient_schedule(db, params, ctx):
    recipient_type = params.get("recipient_type") or ""
    month = params.get("month") or ""
    if recipient_type not in ("patient", "facility", "organization") or not records.calendar_month(month):
        raise ValueError("bad_request")
    # recipient_id is the patient key in patient mode, which the central scan cannot see (#1206).
    if recipient_type == "patient":
        links.require_patient_scope(db, _id(params.get("recipient_id")), ctx.allowed)
    inside = links.in_scope_patient_ids(db, ctx.allowed)
    if params.get("preview") == "1":
        scope, actor = homecare_scope.ledger_scope(params)
        return homecare_recipient_schedules.preview(db, ctx.registry, recipient_type, _id(params.get("recipient_id")),
                                                   month, scope=scope, actor=actor, patients=inside)
    return {"schedule": homecare_recipient_schedules.rows(db, ctx.registry, recipient_type,
                                                          _id(params.get("recipient_id")), month, patients=inside)}


def _read_online_meetings(db, params, ctx):
    if not params.get("day") and params.get("patient"):
        # 患者のこれからの面談（今日以降）。日付の指定があればその日だけ。
        return {"items": homecare_online_meetings.upcoming(db, int(params["patient"]), params.get("from") or visits.site_today())}
    return {"items": homecare_online_meetings.of_day(db, params["day"], patient_id=params.get("patient"))}


def _write_online_meeting_record(db, body, op, ctx):
    return {"meeting_id": homecare_online_meetings.record(
        db, body["patient_id"], body["day"], start_time=body.get("start_time"),
        end_time=body.get("end_time"), link=body.get("link"), note=body.get("note"), now=ctx.now)}


def _write_online_meeting_cancel(db, body, op, ctx):
    homecare_online_meetings.cancel(db, body["meeting_id"], now=ctx.now)
    return {"cancelled": True}


def _read_notice_drafts(db, params, ctx):
    states = tuple(params.get("states", "").split(",")) if params.get("states") else ("unsent", "hand_edited", "approved")
    items = homecare_notice_drafts.list_drafts(db, day=params.get("day"), states=states)
    names = {row["patient_id"]: row["name"] for row in db.execute("SELECT patient_id, name FROM patients")}
    for item in items:
        item["patient_name"] = names.get(item["patient_id"], "")
    return {"items": items}


def _write_notice_generate(db, body, op, ctx):
    return homecare_notice_drafts.generate(
        db, body["patient_id"], body["day"], notified=body.get("notified"),
        current=body["current"], office_name=body["office_name"],
        schedule_version=body["schedule_version"], now=ctx.now,
        link_generation=body.get("link_generation"))


def _write_notice_draft_edit(db, body, op, ctx):
    return homecare_notice_drafts.edit_tx(db, body["draft_id"], body["text"],
                                          actor=body.get("actor"), now=ctx.now)


def _write_notice_draft_approve(db, body, op, ctx):
    if not body.get("reason"):
        raise ValueError("bad_request")
    return homecare_notice_drafts.approve_tx(db, body["draft_id"], approver=body.get("actor") or "unknown",
                                             reason=body["reason"], expires_at=body.get("expires_at"), now=ctx.now)


def _write_notice_draft_cancel(db, body, op, ctx):
    return homecare_notice_drafts.cancel_tx(db, body["draft_id"], now=ctx.now)


def _read_reply_drafts(db, params, ctx):
    patient = params.get("patient")
    items = homecare_reply_drafts.list_drafts(db, patient_id=int(patient) if patient else None)
    names = {row["patient_id"]: row["name"] for row in db.execute("SELECT patient_id, name FROM patients")}
    for item in items:
        item["patient_name"] = names.get(item["patient_id"], "")
    return {"items": items}


def _write_reply_create(db, body, op, ctx):
    return homecare_reply_drafts.create_tx(
        db, body["patient_id"], body["project_id"], body["parent_post"],
        body["parent_version"], body["text"],
        machine_generated=bool(body.get("machine_generated")), now=ctx.now,
        link_generation=body.get("link_generation"))


def _write_reply_edit(db, body, op, ctx):
    return homecare_reply_drafts.edit_tx(db, body["reply_id"], body["text"], now=ctx.now)


def _write_reply_approve(db, body, op, ctx):
    if not body.get("reason"):
        raise ValueError("bad_request")
    return homecare_reply_drafts.approve_tx(db, body["reply_id"], approver=body.get("actor") or "unknown",
                                            reason=body["reason"], now=ctx.now)


def _write_reply_cancel(db, body, op, ctx):
    return homecare_reply_drafts.cancel_tx(db, body["reply_id"], now=ctx.now)




def _read_office_board(db, params, ctx):
    return homecare_office_board.board(db, params["day"])


def _read_monthly_review(db, params, ctx):
    return homecare_monthly_review.review(db, int(params["facility"]), params["month"])


def _read_assignment_proposals(db, params, ctx):
    return homecare_assignment_proposals.proposals(db, ctx.registry, params["day"])


def _read_route_table(db, params, ctx):
    staff = params.get("staff")
    return homecare_route_table.day(db, params["day"], staff_id=int(staff) if staff else None)


def _read_sites(db, params, ctx):
    return homecare_sites.listed(db, include_retired=bool(params.get("include_retired")))


def _read_cover_proposals(db, params, ctx):
    return homecare_cover_proposals.proposals(db, int(params["staff"]), params["day"])


def _read_absence_proposals(db, params, ctx):
    return homecare_absence_proposals.of_patient(db, int(params["patient"]))


def _read_round_outcomes(db, params, ctx):
    return homecare_round_outcomes.of_round(db, int(params["round"]))


def _read_round_outcome_trail(db, params, ctx):
    return homecare_round_outcomes.trail(db, int(params["visit"]))


def _read_sheet_issue(db, params, ctx):
    return homecare_sheet_issues.of_issue(db, int(params["issue"]))


def _read_sheet_issues(db, params, ctx):
    return homecare_sheet_issues.issues_of(db, int(params["facility"]))


def _read_sheet_unconfirmed(db, params, ctx):
    return homecare_sheet_issues.unconfirmed(db, int(params["facility"]))


def _read_sheet_line_versions(db, params, ctx):
    return homecare_sheet_issues.diff_versions(db, int(params["patient"]), params["change_key"])


def _read_partner_overview(db, params, ctx):
    return homecare_partners.overview(db, int(params["organization"]), today=params.get("today") or "")


def _read_partners(db, params, ctx):
    return homecare_partners.listed(db, today=params.get("today") or "")


def _read_meeting_inquiries(db, params, ctx):
    return homecare_meeting_inquiries.of_meeting(db, int(params["meeting_id"]))


def _read_meeting_inquiry_history(db, params, ctx):
    return {"items": homecare_meeting_inquiries.history(db, int(params["inquiry_id"]))}


def _read_meetings(db, params, ctx):
    return meetings.meeting_list(db, ctx.registry, _id(params.get("patient")))


def _read_meetings_on(db, params, ctx):
    day = params.get("day") or ""
    rows = meetings.on_day(db, day, patients=_visit_patients(db, params, ctx)(day))
    return {"items": meetings.with_module_parts(db, ctx.registry, rows)}


def _read_suggestions(db, params, ctx):
    patient = params.get("patient")
    scope, actor = homecare_scope.ledger_scope(params)
    ids = homecare_scope.visit_filter(db, scope, actor=actor)
    items = suggestions.pending(db, patient_id=_id(patient) if patient else None, patient_ids=ids,
                                allowed_projects=ctx.allowed, scope_patients=links.in_scope_patient_ids(db, ctx.allowed),
                                before=_id(params["before"]) if params.get("before") else None,
                                kind=params.get("kind") or None, limit=101)
    page = items[:100]
    current = None
    for item in page:
        if item["kind"] in suggestions.KINDS:
            if current is None:
                current = links.personal_channels(links.current_rows(db), allowed=ctx.allowed)
            item["source_current"] = suggestions.source_current(item["kind"], item["patient_id"], item["evidence"], current)
    suggestions.mark_post_state(page, ctx.care_events)
    return {"items": page, "next_before": items[99]["suggestion_id"] if len(items) > 100 else None,
            "retention_days": suggestions.RETENTION_DAYS,
            "kinds": {kind: declared.label for kind, declared in suggestions.KINDS.items()},
            "statuses": suggestions.STATUSES, "reject_reasons": suggestions.REJECT_REASONS}


def _require_patients_in_scope(db, ids, allowed):
    """``links.require_patient_scope`` for a list, from one read of the scope's patients. A write calls it
    inside its own transaction."""
    inside = links.in_scope_patient_ids(db, allowed) if ids else None
    if inside is not None and any(positive(patient_id) and patient_id not in inside for patient_id in ids):
        raise ValueError("project_not_allowed")


def _check_proposal_scope(db, params, ids, allowed):
    """Refuse proposed patients the launch scope does not reach, then the display filter's own check.

    The central scan cannot see the ``patients`` list key, so the launch scope is enforced here:
    every proposed patient must be in scope, exactly as a direct ``patient`` key would be (#1206).
    The display filter (all/mine/facility) is the screen's own narrowing and stays a ``bad_scope``."""
    _require_patients_in_scope(db, ids, allowed)
    scope, actor = homecare_scope.ledger_scope(params)
    target_day = params.get("day")
    if target_day is not None and not records.calendar_date(target_day):
        raise ValueError("bad_request")
    if scope != "all" and not set(ids) <= homecare_scope.scope_patients(db, scope, actor=actor, today=target_day):
        raise ValueError("bad_scope")


def _read_external_visits(db, params, ctx):
    rows = external.of_patient(db, _id(params.get("patient")))
    if ctx.allowed is not None:
        # The patient's own schedule can include entries shared by their current facility.
        shared = [row for row in rows if row.get("from_facility")]
        if shared and not _facility_in_scope(db, shared[0]["facility_id"], ctx.allowed):
            for row in shared:
                row["facility_read_only"] = True
    return {"items": rows, "kinds": external.kinds(ctx.registry), "labels": external.labels(ctx.registry), "rules": external.RULES, "sources": external.SOURCES}


def _facility_in_scope(db, facility_id, allowed, *, today=None):
    """Match the patient's schedule, including the last day of a stay and excluding future arrivals."""
    if allowed is None:
        return True
    if not positive(facility_id):
        return False
    residents = homecare_facilities.residents(db, facility_id=facility_id, today=today or visits.site_today())
    return bool(residents) and residents <= links.in_scope_patient_ids(db, allowed)


def _require_facility_scope(db, facility_id, allowed):
    """Refuse facility-wide rows in a restricted launch unless every active resident is in scope (#1147)."""
    if not _facility_in_scope(db, facility_id, allowed):
        raise ValueError("project_not_allowed")


def _read_external_visit_occurrences(db, params, ctx):
    patient = params.get("patient")
    links.require_row_patient_scope(db, "external_visits", "external_id", _id(params.get("id")), ctx.allowed)
    row = external.get(db, _id(params.get("id")))
    if row["patient_id"] is None:
        _require_facility_scope(db, row["facility_id"], ctx.allowed)
    if patient in (None, ""):
        return {"dates": external.occurrences(row)}
    return external.preview(db, row, _id(patient), day=params.get("date"))


def _read_patient_preferences(db, params, ctx):
    return {"preferences": homecare_preferences.of_patient(db, _id(params.get("patient")))}


def _read_urgent_staffing(db, params, ctx):
    day = params.get("day") or visits.site_today()
    kind = params.get("kind") or None
    try:
        minutes = int(params["minutes"]) if params.get("minutes") else None
    except ValueError:
        raise ValueError("bad_request") from None
    if (not records.calendar_date(day)
            or kind is not None and kind not in ctx.registry.visit_kinds):
        raise ValueError("bad_request")
    return homecare_urgent.staffing(db, ctx.registry, day, minutes=minutes, kind=kind,
                                    not_before=params.get("not_before") or None)


def _read_organizations(db, params, ctx):
    result = {"items": homecare_organizations.list_all(db, include_inactive=params.get("inactive") == "1")}
    if params.get("picker") == "1":
        result.update(kinds=homecare_organizations.KINDS, relations=homecare_organizations.RELATIONS,
                      facilities=homecare_organizations.available_facilities(db))
    return result


def _read_organization(db, params, ctx):
    org_id = _id(params.get("id"))
    result = {"contacts": homecare_organizations.contacts_of(db, org_id)}
    # The patient register needs a contact picker, never the organization's other patients.
    if params.get("contacts_only") != "1":
        result["patients"] = homecare_organizations.patients_of(db, org_id,
                                                                patients=links.in_scope_patient_ids(db, ctx.allowed))
    return result


def _read_patient_organizations(db, params, ctx):
    patient_id = _id(params.get("patient"))
    result = {"items": homecare_organizations.of_patient(db, patient_id)}
    if params.get("professionals") == "1":
        from homecare_team_review import contact_version
        for row in result["items"]:
            row["phone_version"] = contact_version(row, None)
            if row.get("contact"):
                row["contact"]["phone_version"] = contact_version(row, row["contact"])
        result["professionals"] = homecare_professionals.active(
            db, patient_id, allowed=ctx.allowed, mcs_patients=ctx.mcs_patients)
    return result


def _read_team(db, params, ctx):
    from homecare_team_view import read
    patients = _visit_patients(db, params, ctx)(None)
    if "patient" in params:
        patient = _id(params["patient"])
        if patients is not None and patient not in patients:
            raise ValueError("bad_scope")
        patients = {patient}
    actor = _opt_int(params, "actor")
    limit = _opt_int(params, "limit") or 100
    organization = params.get("organization", "")
    if limit > 200 or not isinstance(organization, str) or len(organization) > 512:
        raise ValueError("bad_request")
    result = read(db, patients, allowed=ctx.allowed, observe=ctx.professional_posts,
                  organization=organization, actor=actor, limit=limit, offset=records.page_offset(params))
    if actor is None or not records.actor_is_admin(db, actor):
        result.pop("metrics", None)
    if "patient" not in params:
        # The cross-patient list is read-only. Detailed histories, contact numbers
        # and submission tokens belong only to the opened patient's comparison.
        for item in result["items"]:
            for key in ("phone", "contacts", "history", "actions", "revision", "proposal"):
                item.pop(key, None)
        result.pop("phone_warnings", None)
        result.pop("phone_versions", None)
        result.pop("rooms", None)
    return result


def _read_professional_candidates(db, params, ctx):
    return homecare_professionals.candidates(db, _id(params.get("patient")), allowed=ctx.allowed,
                                             observe=ctx.professional_posts)


def _read_professional_directory(db, params, ctx, *, collect=homecare_professionals.directory):
    scope, actor = homecare_scope.ledger_scope(params)
    patients = homecare_scope.visit_filter(db, scope, actor=actor)
    return collect(db, patients, allowed=ctx.allowed, observe=ctx.professional_posts)


def _read_professional_roles(db, params, ctx):
    return _read_professional_directory(db, params, ctx, collect=homecare_professionals.roles)


def _read_monthly_review(db, params, ctx):
    _require_office_wide(ctx)
    month = params.get("month") or ""
    if not records.calendar_month(month):
        raise ValueError("bad_request")
    return {"review": homecare_monthly.review(db, ctx.registry, month)}


def _read_handover_changed(db, params, ctx):
    month = params.get("month") or ""
    if not records.calendar_month(month):
        raise ValueError("bad_request")
    inside = links.in_scope_patient_ids(db, ctx.allowed)
    return {"handovers": homecare_handovers.changed_after_handover(db, ctx.registry, month, patients=inside)}


def _read_recipient_schedule_stale(db, params, ctx):
    month = params.get("month") or ""
    if not records.calendar_month(month):
        raise ValueError("bad_request")
    found = homecare_recipient_schedules.stale(db, ctx.registry, month)
    # The hash comparison itself stays office-wide; only the display of patient-type rows is scoped (#1206).
    inside = links.in_scope_patient_ids(db, ctx.allowed)
    if inside is not None:
        found = [row for row in found if row["recipient_type"] != "patient" or row["recipient_id"] in inside]
    return {"stale": found}


def _slot_horizon(day, params):
    horizon = params.get("days", "1")
    if horizon not in ("1", "7") or (horizon == "7" and day > "9999-12-25"):
        raise ValueError("bad_request")
    return int(horizon)


def _read_free_slots(db, params, ctx):
    day = params.get("day") or ""
    try:
        minutes = int(params.get("minutes") or 30)
    except ValueError:
        raise ValueError("bad_request") from None
    if not records.calendar_date(day) or not 5 <= minutes <= 600:
        raise ValueError("bad_request")
    kind = params.get("kind") or None
    default = homecare_schedule.VisitRules(db).default.public()
    if params.get("compare") == "1":
        # An explicit horizon lets a client distinguish an older one-day answer from six busy days.
        horizon = _slot_horizon(day, params)
        if kind:
            raise ValueError("bad_request")
        slots = homecare_schedule.free_slots(db, ctx.registry, day, minutes, horizon_days=horizon,
                                             include_done=True, include_empty=True)
        return {"slots": slots, "compare": True, "days": horizon, "visit_default": default}
    return {"slots": homecare_schedule.free_slots(db, ctx.registry, day, minutes, kind=kind), "visit_default": default}


def _visit_to_move(db, params, ctx):
    visit_id = _id(params.get("id"))
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, ctx.allowed)
    return visits.visit(db, visit_id)


def _read_visit_move_slots(db, params, ctx):
    """Offer times for one visible visit. Other patients' bookings block time without identifying them."""
    row = _visit_to_move(db, params, ctx)
    day = params.get("day", row["visit_date"])
    if row["status"] != "planned" or not records.calendar_date(day):
        raise ValueError("bad_request")
    horizon = _slot_horizon(day, params)
    minutes = homecare_schedule.separate_minutes(db, row, day)
    slots = homecare_schedule.free_slots(db, ctx.registry, day, max(5, minutes.value),
                                         kind=row["kind"], horizon_days=horizon, include_done=True,
                                         moving_visit=row["visit_id"], patient_id=row["patient_id"],
                                         position_patient_ids=links.in_scope_patient_ids(db, ctx.allowed))
    going = [entry["staff_id"] for entry in row.get("companions", ())]
    return {"visit_id": row["visit_id"], "version": row["version"], "days": horizon, "slots": slots,
            "visit_minutes": minutes.public(),
            **({"companion_busy": homecare_schedule.busy_spans(db, ctx.registry, going, day, horizon_days=horizon,
                                                               moving_visit=row["visit_id"])} if going else {})}


def _read_visit_move_preview(db, params, ctx):
    """Preview a new or existing planned visit. A note or other free text never belongs in this URL."""
    if ("id" in params) == ("patient" in params):
        raise ValueError("bad_request")
    creating = "patient" in params
    if creating:
        patient_id = _id(params["patient"])
        records.get(db, "patient", patient_id)
        row = {"patient_id": patient_id, "visit_id": None, "version": None, "round_id": None,
               "status": "planned", "visit_date": None, "start_time": None, "staff_id": None}
    else:
        row = _visit_to_move(db, params, ctx)
    day = params.get("visit_date") or row["visit_date"]
    if not records.calendar_date(day):
        raise ValueError("bad_request")
    staff = params.get("staff_id")
    if staff is None:
        staff = row["staff_id"]  # 引数がないときだけ現在の担当。空は「担当なし」で判定する
    elif staff in ("", "none"):
        staff = None
    else:
        try:
            staff = int(staff)
        except (TypeError, ValueError):
            raise ValueError("bad_request") from None
    start_time = params.get("start_time")
    if start_time in (None, ""):
        start_time = row["start_time"]
    elif start_time == "none":
        # The HTTP query drops empty values. An explicit clearing must differ from omission.
        start_time = None
    elif not records.clock_time(start_time):
        raise ValueError("bad_request")
    kind = params.get("kind")
    if kind is not None and not visits.kind_allowed(ctx.registry, kind, row.get("kind")):
        raise records.InvalidFields(["kind"])
    hypothetical = dict(row, visit_date=day, staff_id=staff, start_time=start_time)
    if kind is not None:
        hypothetical["kind"] = kind
    going = params.get("companions")  # 引数がないときは今の同行のまま。noneは全員を外す
    if going is not None:
        going = [] if going == "none" else [_id(member) for member in going.split(",")]
    hypothetical["companions"] = visits.going_along(db, row, staff, going)
    if "planned_minutes" in params:
        minutes = params["planned_minutes"]
        hypothetical["planned_minutes"] = None if minutes == "none" else _id(minutes)
    minutes = hypothetical.get("planned_minutes")
    if minutes is not None and (minutes > 600 or start_time and records.clock_minutes(start_time) + minutes > 1440):
        raise records.InvalidFields(["planned_minutes"])
    if params.get("as_planned") == "1":
        hypothetical["status"] = "planned"
    detached = visits.leaves_round(db, row, hypothetical)
    if detached:
        hypothetical["round_id"] = None
    separate = creating or (row["visit_date"], row["staff_id"]) != (day, staff) or detached
    if not separate and row["status"] != "planned" and hypothetical["status"] == "planned":
        # Restoring the last cancelled or completed member adds one stop, rejoining a live round adds none.
        separate = row["round_id"] is None or db.execute(
            "SELECT 1 FROM visits WHERE round_id=? AND status='planned' AND staff_id=? AND visit_date=? LIMIT 1",
            (row["round_id"], staff, day)).fetchone() is None
    warnings = homecare_schedule.planned_visit_warnings(
        db, ctx.registry, hypothetical, preview_separate=separate,
        position_patient_ids=links.in_scope_patient_ids(db, ctx.allowed))
    return {**homecare_schedule.visit_day(db, hypothetical), "leaves_round": detached,
            "preview": {key: hypothetical.get(key) for key in
                        ("visit_id", "patient_id", "version", "visit_date", "staff_id", "start_time", "kind")},
            "warnings": warnings, "warning_token": homecare_schedule.warning_token(warnings)}


def _read_schedule_checks(db, params, ctx):
    start = params.get("start") or ""
    end = params.get("end") or ""
    if not start and not end:
        # 既定は来月の1か月（日本時間の今日から数える）
        today = datetime.date.fromisoformat(visits.site_today())
        following = datetime.date(today.year + (today.month == 12), today.month % 12 + 1, 1)
        start, end = records.month_bounds(following.isoformat()[:7])
    if not records.calendar_date(start) or not records.calendar_date(end) or end < start:
        raise records.InvalidFields(["start", "end"])
    if (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(start)).days >= MAX_CHECK_DAYS:
        raise ValueError("period_too_long")
    result = homecare_checks.run(db, ctx.registry, start, end, patient_ids=_visit_patients(db, params, ctx)(None))
    result.update(max_days=MAX_CHECK_DAYS, overlap_minutes=homecare_schedule.VisitRules(db).default.value)
    return {"check": result}


def _read_availability(db, params, ctx):
    return {"items": homecare_availability.all_staff(db)}


def _read_duties(db, params, ctx):
    """The duty month grid: kinds, the month's rows, the office duty phone and the consecutive limit."""
    today = params.get("month") or visits.site_today()
    year, month_no = (int(part) for part in str(today)[:7].split("-"))
    return {"kinds": homecare_duty.kinds(db), "items": homecare_duty.month(db, year, month_no),
            "phone": homecare_duty.phone(db, ctx.registry),
            "consecutive_limit": homecare_duty.consecutive_limit(db, ctx.registry),
            "month": f"{year:04d}-{month_no:02d}"}


def _read_shifts(db, params, ctx):
    """The shift month grid: kinds, corrections and the resolved state of every member's day (#656)."""
    today = params.get("month") or visits.site_today()
    year, month_no = (int(part) for part in str(today)[:7].split("-"))
    grid = homecare_shifts.month(db, year, month_no)
    grid["month"] = f"{year:04d}-{month_no:02d}"
    return grid


def _read_referrals(db, params, ctx):
    """The inquiry ledger for the office list (#669). A declined inquiry is returned with its name."""
    stage = params.get("stage")
    return {"items": homecare_referrals.listed(db, stage=None if stage in (None, "") else stage),
            "declined_matches": homecare_referrals.match_declined(db, params["match"])
            if params.get("match") else []}


def _read_building_counts(db, params, ctx):
    month = params.get("month") or ""
    if not month or len(month) != 7:
        raise ValueError("invalid_params")
    return homecare_building_counts.building_counts(db, ctx.registry, month)


def _read_disasters(db, params, ctx):
    return {"items": homecare_disasters.listed(db)}


def _read_disaster_roster(db, params, ctx):
    tag_ids = params.get("tag_ids")
    ids = [int(x) for x in str(tag_ids).split(",") if x.strip()] if tag_ids else None
    return homecare_disasters.roster(db, int(params["disaster_id"]), tag_ids=ids,
                                     district=params.get("district") or None)


def _read_disaster_history(db, params, ctx):
    return {"items": homecare_disasters.history(db, int(params["disaster_id"]), int(params["patient_id"]))}


def _read_referral_handoff(db, params, ctx):
    """The confirmed conditions a started inquiry hands to the first-visit form (#1950)."""
    return homecare_referrals.handoff(db, _id(params.get("referral")))


def _read_office_monthly(db, params, ctx):
    """The office's monthly numbers, counted from the ledger's current records (#669)."""
    start, end = params.get("start"), params.get("end")
    if not start or not end:
        raise ValueError("bad_request")
    return homecare_referrals.monthly(db, start, end, registry=ctx.registry)


def _read_import_status(db, params, ctx):
    """The office's intake overview: per source the last receipt, holds and record states (#632)."""
    return homecare_imports.status(db)


def _read_external_intakes(db, params, ctx):
    """Held external-number records with their graded candidates and any active binding (#634)."""
    rows = homecare_external_ids.pending(db, include_resolved=params.get("all") == "1")
    return {"items": rows}


def _read_duty_now(db, params, ctx):
    """The current and next duty rows with the office duty phone, for 今日 and 事業所."""
    at = params.get("at") or visits.site_now().strftime("%Y-%m-%dT%H:%M")
    return {"now": homecare_duty.on_duty(db, at), "next": homecare_duty.next_duty(db, at),
            "phone": homecare_duty.phone(db, ctx.registry), "at": at,
            "pending_swaps": homecare_duty.pending_swaps(db)}


def _read_series(db, params, ctx):
    patient_id = _id(params.get("patient"))
    if "id" in params or "rule" in params:
        return homecare_series.preview(db, ctx.registry, patient_id, params)
    return {"items": homecare_series.of_patient(db, patient_id), "rules": homecare_series.RULES}


def _read_history_visit(db, params, ctx):
    links.require_row_patient_scope(db, "visits", "visit_id", _id(params.get("id")), ctx.allowed)
    return homecare_history.of_visit(db, _id(params.get("id")), offset=records.page_offset(params))


def _read_history_patient(db, params, ctx):
    through = _id(params.get("through")) if "through" in params else None
    return homecare_history.of_patient(db, _id(params.get("patient")), offset=records.page_offset(params),
                                       through=through)


def _read_history_day(db, params, ctx):
    return homecare_history.of_day(db, params.get("date") or "", offset=records.page_offset(params),
                                   patients=links.in_scope_patient_ids(db, ctx.allowed))


def _read_history_batch(db, params, ctx):
    return homecare_history.of_batch(db, _id(params.get("id")), patients=links.in_scope_patient_ids(db, ctx.allowed))


def _attach_member_reviews(db, rows, ctx, params):
    """Resolve only registered contacts for the visible page in a single publication."""
    from homecare_team_view import member_review
    if not rows or ctx.professional_posts is None:
        return
    patients = {row["patient_id"] for row in rows if not row.get("manual_destination")}
    if not patients:
        return
    reviews = member_review(db, patients, allowed=ctx.allowed, observe=ctx.professional_posts,
                            actor=(ctx.actor_context or {}).get("staff_id") or _opt_int(params, "actor"))
    for row in rows:
        if not row.get("manual_destination") and row["patient_id"] in reviews:
            row["member_review"] = reviews[row["patient_id"]]


def _day_cards(db, items, day, ctx, *, patients, schedule, params):
    """Enrich only visible visits. The schedule needs display fields, not editable records."""
    if patients is not None:
        items = [row for row in items if row["patient_id"] in patients]
    ids = [row["patient_id"] for row in items]
    residencies = homecare_facilities.residencies_on(db, ids, day)
    conditions = homecare_conditions.primary_of(db, ids)
    allergies = homecare_conditions.allergies_of(db, ids)
    if schedule:
        residencies = {pid: {"label": stay["label"]} for pid, stay in residencies.items()}
        allergies = {pid: {
            "items": [{key: item[key] for key in ("kind", "cause", "symptom")} for item in data["items"]],
            "none": {kind: {"confirmed_on": marker["confirmed_on"]} for kind, marker in data["none"].items()},
        } for pid, data in allergies.items()}
    else:
        memos = homecare_memos.for_visits(db, [row["visit_id"] for row in items])
        for row in items:
            row["memo"] = memos.get(row["visit_id"])
    progress = visits.progress(db, ctx.registry, [row["visit_id"] for row in items],
                               schedule_items=items if schedule else None, schedule_context=ctx if schedule else None)
    tags = homecare_tags.for_patients(db, ids, "list")
    for row in items:
        pid = row["patient_id"]
        # A visit whose place is agreed each time shows nothing else of the home either (visit_history.attach_tasks).
        if pid in tags and row["kind"] not in ctx.registry.manual_destinations:
            row["tags"] = tags[pid]
        if row["visit_id"] in progress:
            row["progress"] = progress[row["visit_id"]]
        row.update(current_residency=residencies.get(pid), primary_condition=conditions.get(pid),
                   allergies=allergies.get(pid))
    homecare_contacts.attach_visit_contacts(db, items)
    items = visit_history.attach_tasks(db, items, ctx.registry)
    _attach_member_reviews(db, items, ctx, params)
    return items


def _read_carryovers(db, params, ctx):
    visit_id = _id(params["visit"]) if "visit" in params else None
    target_id = _id(params["target"]) if "target" in params else None
    for key in (visit_id, target_id):
        if key is not None:
            links.require_row_patient_scope(db, "visits", "visit_id", key, ctx.allowed)
    return {"items": carryovers.for_patient(db, _id(params.get("patient")), visit_id=visit_id, target_id=target_id,
                                            modules=ctx.registry.bundled)}


def _read_visits(db, params, ctx):
    visit_id = _id(params["visit"]) if "visit" in params else None
    if params.get("date"):
        if visit_id is not None or "on" in params:
            raise ValueError("bad_request")
        day = params["date"]
        items = homecare_schedule.visits_for_day(db, day)
        return {"items": _day_cards(db, items, day, ctx, patients=_visit_patients(db, params, ctx)(day),
                                    schedule=False, params=params)}
    patient_id = _id(params.get("patient"))

    def fetch(limit, offset):
        return visits.for_patient(db, patient_id, limit=limit, offset=offset, visit_id=visit_id, on=params.get("on"))

    result = visit_history.page(db, ctx.registry, patient_id, params, fetch, visit_id=visit_id)
    _attach_member_reviews(db, result["items"], ctx, params)
    return result


def _visit_patients(db, params, ctx):
    """A function from a visit day to the patients it may show: the launch scope and the selected scope as of that day.

    A read over a period that is not split by day passes None for the scope as of today."""
    scope, actor = homecare_scope.ledger_scope(params)
    inside = links.in_scope_patient_ids(db, ctx.allowed)

    def on(day):
        if day is not None and not records.calendar_date(day):
            raise ValueError("bad_request")
        return links.compose_scope(inside, homecare_scope.visit_filter(db, scope, actor=actor, day=day))
    return on


def _read_days(db, params, ctx):
    scope, actor = homecare_scope.ledger_scope(params)
    kind = params.get("kind") or None
    if kind is not None and (not isinstance(kind, str) or kind not in ctx.registry.visit_kinds):
        raise ValueError("bad_request")
    return {"days": homecare_scope.visit_counts(db, params.get("from"), view=params.get("view"), scope=scope,
                                               actor=actor, allowed=ctx.allowed, kind=kind)}


def _read_sheet(db, params, ctx):
    patient_id = _id(params.get("patient"))
    part = params.get("part")
    if part not in (None, "overview", "details"):
        raise ValueError("bad_request")
    scope, actor = homecare_scope.ledger_scope(params)
    today = visits.site_today()
    if scope != "all" and patient_id not in homecare_scope.scope_patients(db, scope, actor=actor, today=today):
        raise ValueError("bad_scope")
    result = sheet(db, patient_id, registry=ctx.registry, mcs_patients=ctx.mcs_patients,
                   allowed=ctx.allowed, today=today, part=part)
    if part != "details" and not result.get("clinical_restricted"):
        summary = {"patient_id": patient_id}
        _attach_member_reviews(db, [summary], ctx, params)
        if "member_review" in summary:
            result["member_review"] = summary["member_review"]
    return result


def _mark_facility_posts(db, patient_id, allowed, timeline):
    """Only decorate this patient's copy of the page. Do not change the shared room or its snapshot."""
    rows = timeline.get("items", ())
    if not any(row.get("organization") and row.get("body_state") == "full" for row in rows):
        return timeline
    now = visits.site_now()
    today = now.date().isoformat()
    match = homecare_facilities.post_affiliation(db, patient_id, today)
    if not match or not _facility_in_scope(db, match[0], allowed, today=today):
        return timeline
    _, organization, start = match
    end = now.timestamp()

    def marked(row):
        at = row.get("posted_at_ts")
        if (row.get("body_state") == "full" and row.get("organization") == organization
                and type(at) in (int, float) and start <= at <= end):
            return {**row, "facility_affiliation_match": True}
        return row

    return {**timeline, "items": [marked(row) for row in rows]}


def _read_sheet_timeline(db, params, ctx):
    """Read exactly one page under the patient's current link. A changed target invalidates pagination."""
    patient_id, projects = homecare_sheet.sources(db, params, ctx)
    cursor = params.get("cursor")
    expected = _id(params["project"]) if "project" in params else None
    if cursor is not None and (not cursor or expected is None):
        raise ValueError("bad_request")
    shortcut = "shortcut" in params
    if shortcut and (params["shortcut"] not in ("1", "latest") or cursor is not None or expected is None):
        raise ValueError("bad_request")
    # Echo only the caller's own identifier until the current room has been verified.
    missing = {"patient": {"patient_id": patient_id} if "patient" in params else {}, "mcs": {"project_id": None}}
    if not projects or expected is not None and expected not in projects:
        return missing
    with ctx.sheet_reader(projects) as (rooms, render):
        channel = homecare_sheet.sheet_channel(db, patient_id, rooms, (), ctx.allowed)
        project = channel.get("project_id")
        if not project or expected is not None and project != expected:
            return missing
        timeline = render(channel, timeline=True, cursor=cursor, latest=params.get("shortcut") == "latest")
        if "patient" in params and not channel.get("restricted") and not channel.get("on_hold"):
            timeline = _mark_facility_posts(db, patient_id, ctx.allowed, timeline)
        patient = {"patient_id": patient_id}
        if not cursor and not shortcut:
            row = records.get(db, "patient", patient_id)
            patient = {key: row[key] for key in ("patient_id", "name", "kana", "status", "birth_date")}
        if shortcut:
            channel = {key: channel[key] for key in ("project_id", "project_ids", "kind") if key in channel}
        # The browser checks the envelope's generation before it accepts any part of an MCS response.
        return {"patient": patient, "mcs": channel, "timeline": timeline,
                "snapshot": timeline["snapshot"], "warnings": timeline["warnings"]}


@contextmanager
def _sheet_post_source(db, params, ctx, *, chat=False):
    patient_id, projects = homecare_sheet.sources(db, params, ctx, workspace=chat)
    source, message = _id(params.get("project")), _id(params.get("message"))
    if source not in projects or ctx.allowed is not None and source not in ctx.allowed:
        raise ValueError("project_not_allowed")
    with ctx.sheet_reader(projects) as (rooms, render):
        channel = homecare_sheet.sheet_channel(db, patient_id, rooms, (), ctx.allowed)
        if source not in channel.get("project_ids", (channel.get("project_id"),)):
            raise ValueError("project_not_allowed")
        if chat and channel.get("kind") != "patient_room":
            raise ValueError("project_not_allowed")
        yield patient_id, channel, render, source, message


def require_sheet_attachment(db, params, *, allowed, sheet_reader, projects, chat):
    """Recheck the displayed patient and complete channel before opening an original."""
    ctx = homecare_registry.context(allowed=allowed, sheet_reader=sheet_reader)
    with read_snapshot(db):
        links.require_params_in_scope(db, allowed, params)
        with _sheet_post_source(db, params, ctx, chat=chat) as (_, channel, render, source, message):
            if tuple(channel.get("project_ids", [channel["project_id"]])) != projects:
                raise ValueError("project_not_allowed")
            render(channel, part="original", source=source, message=message)


def _read_sheet_post(db, params, ctx):
    """Read a post from its original room, only while the chart still displays that room."""
    part = params.get("part")
    if (part not in ("evidence", "thread", "attachments", "meds")
            or "cursor" in params and (part not in ("thread", "attachments") or not params["cursor"])
            or "page" in params and part != "meds"):
        raise ValueError("bad_request")
    with _sheet_post_source(db, params, ctx) as (patient_id, channel, render, source, message):
        data = render(channel, part=part, source=source, message=message,
                      cursor=params.get("cursor"), page=homecare_sheet.page_number(params.get("page", "0")))
        return {"patient_id": patient_id, "mcs": channel, "data": data,
                "snapshot": data["snapshot"], "warnings": data.get("warnings")}


def _read_patient_workspace(db, params, ctx):
    """The care-board chat workspace: the ledger sheet, module material and source-linked MCS review queues."""
    part = params.get("part")
    if part not in (None, "chat"):
        raise ValueError("bad_request")
    patient_id, projects = homecare_sheet.sources(db, params, ctx, workspace=True)
    project = _id(params["project"]) if "project" in params else None
    with ctx.sheet_reader(projects) as (rooms, render):
        rooms = tuple(rooms)
        if project is not None:
            channel = homecare_sheet.sheet_channel(db, patient_id, rooms, (), ctx.allowed)
            if (channel.get("kind") != "patient_room"
                    or project not in channel.get("project_ids", [channel["project_id"]])
                    or not links.patient_in_scope(db, patient_id, ctx.allowed)):
                raise ValueError("project_not_allowed")
        result = sheet(db, patient_id, registry=ctx.registry, mcs_patients=lambda: rooms, allowed=ctx.allowed,
                       part=part)
        if result.get("clinical_restricted") is True:
            return result
        hook = "compact_chat_workspace" if part == "chat" else "chat_workspace"
        result["workspace_modules"] = {
            module.name: read(db, patient_id)
            for module in ctx.registry.modules if (read := getattr(module.api, hook, None)) is not None
        }
        result["review"] = None
        channel = result["mcs"]
        if channel.get("kind") != "patient_room" or channel["project_id"] is None:
            return result
        data = render(channel, review=True)
        result["review"] = data["review"]
        result["snapshot"] = data["snapshot"]
        if data.get("project_ids"):
            result["review_project_ids"] = data["project_ids"]
    return result


def _read_meta(db, params, ctx):
    ready = [p["code"] for p in inference_runs.purposes(db, params, ctx)["purposes"] if p["state"] == "ready"]
    open_documents = []
    recovery = {}
    for module in ctx.registry.modules:
        # 通常版では項目を増やさず、有効なモジュールが復旧中に止める機能だけを伝える。
        disabled = getattr(module.api, "recovery_features", None)
        if disabled and (features := disabled()):
            recovery[module.name] = features
        for kind in dict.fromkeys(schema.kind for schema in module.documents):
            key = module.document_open_settings.get(kind)
            if key is None or homecare_settings.stored_value(db, module.settings, key) is True:
                open_documents.append(kind)
    return {**ctx.registry.describe(),
            "write_level": launch_level(db, ctx.registry, ctx.actor_context),
            **({"open_documents": open_documents} if open_documents else {}),
            **({"module_recovery": recovery} if recovery else {}),
            **({"ready_inferences": ready} if ready else {}),
            **_visit_default(db),
            "contact_skip_reasons": homecare_contacts.SKIP_REASONS,
            "meeting_reasons": meetings.REASONS, "meeting_attendance": meetings.ATTENDANCE,
            "facility_kinds": homecare_facilities.FACILITY_KINDS,
            "specified_labels": homecare_facilities.SPECIFIED_LABELS,
            "night_nursing_labels": homecare_facilities.NIGHT_NURSING_LABELS,
            "specified_kinds": list(homecare_facilities.SPECIFIED_KINDS),
            # Creates a form may resend with the same request_key after a lost answer.
            "request_key_ops": sorted(homecare_write_requests.OPS)}


def _read_staff(db, params, ctx):
    # The resident server replaces actor with the authenticated session member.
    # A local operator needs the complete register to set up the first login.
    actor = _opt_int(params, "actor")
    manage = actor is None or records.actor_is_admin(db, actor)
    items = records.staff_list(db)
    for row in items:
        if not manage and row["staff_id"] != actor:
            row.pop("tailscale_login", None)
    return {"items": items}


def _read_identity_candidates(db, params, ctx):
    active = {(row["kind"], row["external_id"]) for row in db.execute(
        "SELECT kind,external_id FROM staff_identities WHERE ended_at IS NULL")}
    return {"items": [row for row in ctx.identity_candidates()
                      if (row.get("kind"), row.get("external_id")) not in active]}


def _read_facilities(db, params, ctx):
    return {"items": homecare_facilities.list_facilities(db, patients=links.in_scope_patient_ids(db, ctx.allowed))}


def _read_facility_candidates(db, params, ctx):
    return {"items": homecare_facilities.candidates(db, patients=links.in_scope_patient_ids(db, ctx.allowed))}


def _read_schedule(db, params, ctx):
    if params.get("view") == "chat-step":
        day = params.get("date")
        rows = visits.chat_step(db, day, _id(params.get("patient")), _id(params.get("visit")),
                                 patients=_visit_patients(db, params, ctx)(day))
        return {"visits": homecare_absences.mark_visits(db, day, rows)}
    day = params.get("date") or visits.site_today()
    if params.get("view") not in (None, "overview", "board"):
        raise ValueError("bad_request")
    patients = _visit_patients(db, params, ctx)(day)
    if params.get("view") == "overview":
        return {"visits": visits.day_overview(db, day, patients=patients)}
    if params.get("view") == "board":
        return {"visits": homecare_contacts.attach_visit_contacts(
            db, visits.day_board(db, ctx.registry, day, patients=patients))}
    result = homecare_schedule.for_day(db, day)
    result["visits"] = _day_cards(db, result["visits"], day, ctx, patients=patients, schedule=True, params=params)
    return result


def _read_rounds(db, params, ctx):
    facility, day = params.get("facility"), params.get("date") or visits.site_today()
    scope, actor = homecare_scope.ledger_scope(params)
    items = homecare_rounds.for_day(db, day, facility_id=None if facility in (None, "") else _id(facility),
                                    patients=links.in_scope_patient_ids(db, ctx.allowed))
    for row in items:
        # The return list rides the same read so the round card never renders it from a second,
        # possibly stale, request (#1954). Its rows re-use the visits and versions already shown.
        pending = homecare_rounds.pending_returns(db, ctx.registry, row["round_id"], allowed=ctx.allowed)
        row["returns"] = {"items": pending["items"], "followups": len(pending["followups"]),
                          "incomplete": pending["incomplete"]}
    return {"items": homecare_scope.rounds_in_scope(items, scope,
                                                    homecare_scope.visit_filter(db, scope, actor=actor, day=day))}


def _read_round_candidates(db, params, ctx):
    unit = params.get("unit")
    return homecare_rounds.candidate_review(db, params.get("date"), facility_id=_id(params.get("facility")),
                                             unit_id=None if unit in (None, "") else _id(unit),
                                             patients=_visit_patients(db, params, ctx)(params.get("date") or ""))


def _read_visit_batches(db, params, ctx):
    visit, absence = params.get("visit"), params.get("absence")
    if params.get("patient") not in (None, ""):
        if params.get("kind") != "core.absence" or visit or absence or params.get("date"):
            raise ValueError("bad_request")
        return {"items": homecare_visit_batches.absence_history(db, _id(params.get("patient")))}
    if visit not in (None, ""):
        links.require_row_patient_scope(db, "visits", "visit_id", _id(visit), ctx.allowed)
    if absence not in (None, ""):
        links.require_row_patient_scope(db, "patient_absences", "absence_id", _id(absence), ctx.allowed)
    return {"items": homecare_visit_batches.list_batches(db, visit_id=None if visit in (None, "") else _id(visit),
                                                         day=params.get("date"), kind=params.get("kind"),
                                                         patients=links.in_scope_patient_ids(db, ctx.allowed),
                                                         absence_id=None if absence in (None, "") else _id(absence))}


def _read_absence_visits(db, params, ctx):
    links.require_row_patient_scope(db, "patient_absences", "absence_id", _id(params.get("absence")), ctx.allowed)
    return homecare_absences.planned_visits(db, ctx.registry, _id(params.get("absence")))


def _read_visit_batch(db, params, ctx):
    batch_id = _id(params.get("id"))
    inside = links.in_scope_patient_ids(db, ctx.allowed)

    if params.get("plan"):
        plan = homecare_visit_batches.revert_plan(db, ctx.registry, batch_id)
        homecare_visit_batches.restrict_batch(plan["batch"], inside, plan=plan)
        return plan
    record = homecare_visit_batches.batch(db, batch_id)
    homecare_visit_batches.restrict_batch(record, inside)
    return {"record": record}


def _read_scope(db, params, ctx):
    # ``mine`` needs the member it belongs to; the resident server puts its session's staff id in ``actor``.
    scope, actor = homecare_scope.ledger_scope(params)
    rooms = ctx.mcs_patients()
    projects = {row["project_id"] for row in rooms if row.get("project_id") is not None}
    resolved = homecare_scope.scope_projects(db, scope, mcs_projects=projects, actor=actor,
                                              rooms=rooms, allowed=ctx.allowed)
    return {"scope": scope, "projects": sorted(resolved["projects"]), "patients": sorted(resolved["patients"]),
            "unlinked": resolved["unlinked"], "unlinked_mcs": resolved["unlinked_mcs"], "as_of": resolved["as_of"]}


def _read_mcs_context(db, params, ctx):
    raw = params.get("projects", "")
    rooms = ctx.mcs_patients()
    visible = {row["project_id"] for row in rooms if row.get("project_id") is not None}
    visible.difference_update(links.unavailable_sources(db, rooms=rooms, allowed=ctx.allowed))
    ids = []
    for value in raw.split(",")[:200]:
        if value.isascii() and value.isdigit() and int(value) in visible:
            ids.append(int(value))
    return {"projects": homecare_mcs_context.projects(db, ids, on_date=visits.site_today())}


def _read_followup_marks(db, params, ctx):
    raw = params.get("items", "")
    return {"items": homecare_followups.marks(db, raw.split(",") if raw else [], known_items=ctx.followup_items)}


def _read_files(db, params, ctx):
    return {"items": homecare_files.of_patient(db, _id(params.get("patient")),
                                               include_withdrawn=params.get("withdrawn") == "1")}


def _read_notices(db, params, ctx):
    today = visits.site_today()
    listed = homecare_notices.listing(db, ctx.registry, today, include_acked=params.get("acked") == "1",
                                      patients=links.in_scope_patient_ids(db, ctx.allowed))
    homecare_contacts.mark_ended(db, listed["items"])
    return listed


def _read_patients(db, params, ctx):
    choices = params.get("choices") == "1"
    partial_id = params.get("partial_id")
    if partial_id is not None and (choices or partial_id != "1" or params.get("directory") != "1"
                                   or not params.get("q", "").strip()):
        raise ValueError("bad_arguments")
    unlinked = params.get("link") == "unlinked"
    mcs_unavailable = False
    if choices:
        linked = links.current(db, allowed=ctx.allowed) if unlinked else {}
    else:
        try:
            rooms = ctx.mcs_patients()
        except (OSError, sqlite3.Error, ValueError):
            # Before the first publication ``mcs_patients`` returns an empty list, so landing here means
            # the rooms could not be read at all. An empty list would mark every channel inactive and show
            # each linked patient as on hold; ``None`` skips the observation-dependent holds instead, and
            # the response says the rooms are unconfirmed (#1216).
            rooms = None
            mcs_unavailable = True
        linked, paused = links.directory_links(db, rooms=rooms, allowed=ctx.allowed)
    patient_id = _id(params["id"]) if choices and "id" in params else None
    visible = None
    if params.get("scope", "all") != "all":
        scope, actor = homecare_scope.ledger_scope(params)
        visible = homecare_scope.scope_patients(db, scope, actor=actor)
    fields = (records.IDENTITY_FIELDS if choices else
              records.DIRECTORY_FIELDS if params.get("directory") == "1" else None)
    rows = records.patient_rows(db, query=params.get("q", ""), fields=fields, patient_id=patient_id,
                                partial_id=partial_id == "1")
    # The register keeps the same identity columns as a picker for linking. An
    # out-of-scope patient never gains a full record just by omitting "directory".
    inside = links.in_scope_patient_ids(db, ctx.allowed)
    if inside is not None:
        rows = ({**row, "in_launch_scope": True} if row["patient_id"] in inside else
                {**{key: row[key] for key in records.IDENTITY_FIELDS}, "in_launch_scope": False}
                for row in rows)
    eligible = (row for row in rows if (visible is None or row["patient_id"] in visible)
                and (not unlinked or row["patient_id"] not in linked))
    if choices:
        return records.page(lambda limit, offset: list(islice(eligible, offset, offset + limit)), params, size=30)
    upcoming = visits.next_planned(db, visits.site_today())
    result = {"items": [{**row, "project_id": linked.get(row["patient_id"]),
                         "next_visit": upcoming.get(row["patient_id"]) if row.get("in_launch_scope", True) else None,
                         **({"mcs_state": "on_hold" if row["patient_id"] in paused else "out_of_scope"}
                            if row["patient_id"] in linked and linked[row["patient_id"]] is None else {})}
                        for row in eligible]}
    tags = homecare_tags.for_patients(
        db, [row["patient_id"] for row in result["items"] if row.get("in_launch_scope", True)], "list")
    for row in result["items"]:
        if row["patient_id"] in tags:
            row["tags"] = tags[row["patient_id"]]
    if mcs_unavailable:
        # The link states above are the ledger's decisions alone, unverified against the MCS rooms.
        result["mcs_unavailable"] = True
    return result


def _register_sections(db, ctx, patient_id, *, visits_only=False, actor=None, focus=None, entry=None):
    """Only the sections mounted by the chosen tab, scoped to one confirmed patient."""
    patient = {"patient": str(patient_id)}
    visit_query = {**patient, "actor": str(actor)} if actor is not None else patient
    if visits_only:
        return {"register": homecare_registry.initial_reads(db, ctx, READS, {"visits": visit_query})}
    providers = [module for module in ctx.registry.modules
                 if getattr(getattr(module, "api", None), "register_sections", None)]
    # Split only when every register provider supports both halves. Legacy hooks take no keywords.
    if focus not in ("work", "rest") or not providers or not all(
            getattr(module.api, "REGISTER_WORK_SECTIONS", None) for module in providers):
        focus = None
    # A shortcut and its expansion must agree, including when a legacy module is enabled.
    if (not isinstance(entry, str) or not providers or (entry == "all") != (focus is None)
            or not all(entry in (getattr(module.api, "REGISTER_ENTRIES", None) or ()) for module in providers)):
        entry = None
    pages = {}
    if focus != "work":
        requests = {key: patient for key in ("visits", "patient-preferences", "external-visits", "meetings", "series")}
        requests["visits"] = visit_query
        requests["organizations"] = {}
        requests["patient-organizations"] = {**patient, "professionals": "1"}
        pages = homecare_registry.initial_reads(db, ctx, READS, requests)
    options = {"focus": focus} if focus else {}
    if entry:
        options.update(entry=entry, actor=actor)
    for module in providers:
        for name, page in module.api.register_sections(db, ctx, patient_id, **options).items():
            pages[f"{module.name}/{name}"] = page
    result = {"register": pages}
    if focus == "work":
        result["register_focus"] = "work"
        if entry:
            result["register_entry"] = entry
    return result


def _read_patient(db, params, ctx):
    patient_id = _id(params.get("patient"))
    row = records.get(db, "patient", patient_id)
    scope = {row["project_id"]: row for row in ctx.mcs_patients()}
    link, project, channel = homecare_sheet.patient_channel(db, patient_id, scope, allowed=ctx.allowed)
    history = links.history(db, patient_id)
    if (link and link["kind"] == "patient_room" and project in scope
            and not channel.get("on_hold") and not channel.get("restricted")
            and any(module.room_confirmation for module in ctx.registry.modules)):
        ids = links.channel_projects(db, project)
        confirmed = links.confirmed_sources(db, patient_id=patient_id, rooms=patient_channels.related(scope, ids))
        if all(pid in scope for pid in ids) and any((patient_id, pid) not in confirmed for pid in ids):
            channel["confirm_revision"] = _room_preview(db, scope, project, link["kind"], ids)["revision"]
    # Keep the version pin for a stale write, never the hidden source or a staff note about it.
    history = [entry if (entry["project_id"] in scope or ctx.allowed is None and entry["link_id"] > 0)
               else {"link_id": entry["link_id"]} for entry in history]
    # A staff member can still link an unlinked patient or review a hold. That
    # workflow needs the identity and revision, never the clinical sections.
    link_data = {
        "mcs": {"project_id": project, **homecare_sheet.link_shape(db, link, count_residents=(
            link is not None and (ctx.allowed is None or link["project_id"] in ctx.allowed))), **channel},
        "history": history,
        "candidates": [] if link else links.candidates(db, patient_id, scope.values()),
    }
    if not links.patient_in_scope(db, patient_id, ctx.allowed):
        keys = ("patient_id", "version") if channel.get("out_of_scope") else ("patient_id", "version", "name")
        return {"patient": {key: row[key] for key in keys}, "clinical_restricted": True, **link_data}
    stays = homecare_facilities.residencies_on(db, [patient_id], visits.site_today(), include_version=True)
    row = {**row, "current_residency": stays.get(patient_id)}
    row["first_visit_on"] = visits.first_done_date(db, patient_id)
    row["keypersons"] = homecare_keypersons.for_patient(db, patient_id)
    row["conditions"] = homecare_conditions.for_patient(db, patient_id)
    row["allergies"] = homecare_conditions.allergies_for_patient(db, patient_id)
    row["allergies_digest"] = homecare_conditions.allergies_digest(patient_id, row["allergies"])
    if params.get("profile") == "1":
        row["profile"] = homecare_profiles.for_patient(db, patient_id, registry=ctx.registry)
    sections = {}
    if params.get("register") == "1" or params.get("visits") == "1":
        # Keep the register on the same room identities used for this patient's channel.
        register_ctx = homecare_registry.context(**{**vars(ctx), "mcs_patients": lambda: list(scope.values())})
        sections = _register_sections(db, register_ctx, patient_id, visits_only=params.get("register") != "1",
                                      focus=params.get("register_focus"), entry=params.get("register_entry"),
                                      actor=(ctx.actor_context or {}).get("staff_id") or _opt_int(params, "actor"))
    return {"patient": row, **link_data,
            **sections,
            "team": team.current(db, patient_id),
            "absences": homecare_absences.for_patient(db, patient_id)}


def _read_profile_fields(db, params, ctx):
    return {"pages": homecare_profile_fields.projection(ctx.registry)["pages"]}


def _read_sendable_rooms(db, params, ctx):
    # 送信先に使ってよい部屋と使えない理由。送る側（#674 #677）はこの読取りだけを使う（#726）
    patient_id = _id(params.get("patient"))
    return homecare_sendable.sendable_rooms(db, patient_id, rooms=ctx.mcs_patients(), allowed=ctx.allowed)


def _read_linked(db, params, ctx):
    # The room's kind comes from MCS, so a page can ask before linking; a group room never names one person.
    project = _id(params.get("project"))
    scope = {row["project_id"]: row for row in ctx.mcs_patients()}
    kind = _link_kind(project, ctx.allowed, scope)
    if "header" in params and (params["header"] != "1" or "preview" in params):
        raise ValueError("bad_arguments")
    if params.get("preview") == "1":
        # Confirm the room without returning any other patient's ledger details.
        ids = _check_channel_scope(db, project, ctx.allowed)
        links.require_available(db, ids, rooms=patient_channels.related(scope, ids))
        return {**_room_preview(db, scope, project, kind, ids),
                "in_use": bool(links.patients_of(db, project))}
    rows = links.current_rows(db, project=project, rooms=patient_channels.related(scope, [project]), allowed={project})
    if params.get("header") == "1":
        # The patient header never needs a contact record or the list of other residents.
        patients = {row["patient_id"] for row in rows if row["kind"] == kind}
        selection, actor = homecare_scope.ledger_scope(params)
        if selection != "all":
            patients &= homecare_scope.scope_patients(db, selection, actor=actor)
        if kind == "facility_group":
            return {"kind": kind, "residents": len(patients)}
        person = None
        if len(rows) == len(patients) == 1:
            person = db.execute("SELECT patient_id,name FROM patients WHERE patient_id=?",
                                (rows[0]["patient_id"],)).fetchone()
        return {"kind": kind, "patient": dict(person) if person else None}
    people = {row["patient_id"]: records.get(db, "patient", row["patient_id"]) for row in rows}
    personal = [row["patient_id"] for row in rows if row["kind"] == "patient_room"]
    return {"kind": kind, "patient": people[personal[0]] if len(personal) == 1 else None,
            "patients": [people[patient] for patient in sorted(people)]}


def _read_link_candidates(db, params, ctx):
    if params.get("quiet_only") == "1":
        # The local snapshot reader attaches quiet_rooms after this read. Do not
        # build the unrelated intake list for the final notification check.
        return {"patients": [], "rooms": [], "waiting": []}
    scope = {row["project_id"]: row for row in ctx.mcs_patients()}
    result = _link_candidates(db, scope, ctx.allowed)
    if ctx.allowed is None and result["rooms"]:
        links.intake_teams(db, result["patients"])
    return result


def _link_candidates(db, scope, allowed):
    active = links.reserved_rows(db)
    linked = {row["patient_id"] for row in active}
    taken = {row["project_id"] for row in active}
    rooms = []
    room_heads = links.room_history_heads(db)
    for room in links.available_rooms(db, scope.values(), taken):
        project = room["project_id"]
        preview = _room_preview(db, scope, project, "patient_room", room.get("project_ids", [project]), heads=room_heads)
        public = {key: room[key] for key in ("project_id", "project_ids", "patient_name", "project_type", "fetch_state")
                  if key in room}
        rooms.append({**public, "revision": preview["revision"]})
    waiting = links.attach_reasons(
        rooms, scope, homecare_mcs_import.deferrals(db, scope.values(), allowed=allowed), taken)
    index = links.candidate_index(rooms, taken)
    history = links.history_heads(db)
    # Finish decoding every row before matching, so a later read error still takes precedence.
    # Keep only the fields we use, without filling in missing keys.
    fields = ("patient_id", "name", "kana", "version", "birth_date")
    rows = [{key: row[key] for key in fields if key in row} for row in records.patient_rows(db)]
    patients = []
    for row in rows:
        if row["patient_id"] in linked:
            continue
        patients.append({"patient_id": row["patient_id"], "name": row["name"], "kana": row.get("kana"),
                         "birth_date": row.get("birth_date") if allowed is None else None,
                         "expected_patient_version": row["version"], "expected_history": history.get(row["patient_id"], 0),
                         "candidates": links.matching_rooms(row, index)})
    patients.sort(key=lambda row: (not row["candidates"], row["kana"] or "", row["name"], row["patient_id"]))
    matches = {room["project_id"]: [] for room in rooms}
    for person in patients:
        for candidate in person["candidates"]:
            matches[candidate["project_id"]].append((person["patient_id"], person["expected_patient_version"],
                                                      person["expected_history"]))
    for room in rooms:
        evidence = [room["revision"], room.get("reason"), matches[room["project_id"]]]
        room["intake_revision"] = hashlib.sha256(json.dumps(evidence).encode()).hexdigest()
    return {"patients": patients, "rooms": rooms, "waiting": waiting}


def _check_intake(db, project, scope, allowed, request):
    """Rebuild the exact decision from the visible rooms and patients inside the write transaction."""
    offered = _link_candidates(db, scope, allowed)["rooms"]
    room = next((row for row in offered if row["project_id"] == project), None)
    if (not room or room.get("reason") not in (None, "same_name", "no_name", "no_chart")
            or room["intake_revision"] != request.get("expected_intake")
            or any(not patient_channels.eligible(scope[pid]) for pid in room.get("project_ids", [project]))):
        raise homecare_store.Conflict("version_conflict")


def _read_participation(db, params, ctx):
    return homecare_participation.read(db, ctx.mcs_activity, allowed=ctx.allowed)


def _opt_int(params, name):
    raw = params.get(name)
    if raw in (None, ""):
        return None
    return _id(raw)


def _read_notifications(db, params, ctx):
    actor = _id(params.get("actor"))
    limit = _opt_int(params, "limit") or 50
    # The paging cursor is opaque: a legacy numeric id for newest/oldest, a composite
    # string for severity order. ``listing`` validates its shape per sort mode.
    before = params.get("before") or None
    if type(before) is int:
        before = str(before)
    if before is not None and (not isinstance(before, str) or len(before) > 40):
        raise ValueError("bad_request")
    return homecare_notifications.listing(
        db, actor=actor, _counts_snapshot=True, unread_only=params.get("unread") == "1",
        snoozed_only=params.get("snoozed") == "1", bookmarked_only=params.get("bookmarked") == "1",
        dismissed_only=params.get("dismissed") == "1",
        category=params.get("category") or None, severity=params.get("severity") or None,
        query=params.get("q", ""), sort=params.get("sort") or None,
        limit=limit, before=before,
        allowed_projects=ctx.allowed)


def _read_notifications_poll(db, params, ctx):
    actor = _id(params.get("actor"))
    raw_after = params.get("after_id") or "0"
    if not (isinstance(raw_after, str) and raw_after.isascii() and raw_after.isdigit()):
        raise ValueError("bad_request")
    return homecare_notifications.poll(
        db, actor=actor, _counts_snapshot=True, after_id=int(raw_after), initial=params.get("initial") == "1",
        allowed_projects=ctx.allowed, due_snoozes=ctx.due_snoozes)


def _read_notification_prefs(db, params, ctx):
    return homecare_notifications.prefs(db, _id(params.get("actor")))


def _read_handover(db, params, ctx):
    actor = _id(params.get("actor"))
    hours = _opt_int(params, "hours") or 24
    return homecare_notifications.handover_summary(
        db, actor=actor, hours=hours, allowed_projects=ctx.allowed, overview=params.get("overview") == "1")


def _read_patient_collab(db, params, ctx):
    return homecare_notifications.patient_brief(
        db, _id(params.get("patient")), actor=_id(params.get("actor")),
        allowed_projects=ctx.allowed)


def _read_messages(db, params, ctx):
    actor = _id(params.get("actor"))
    return homecare_messages.listing(
        db, actor=actor, channel=params.get("channel") or None,
        patient_id=_opt_int(params, "patient"), project_id=_opt_int(params, "project"),
        only_mentions=params.get("mentions") == "1", unacked_only=params.get("unacked") == "1",
        unresolved_only=params.get("unresolved") == "1", bookmarked_only=params.get("bookmarked") == "1",
        query=params.get("q", ""), limit=_opt_int(params, "limit") or 40,
        before=params.get("before") or None, allowed_projects=ctx.allowed)


def _read_message(db, params, ctx):
    return {"record": homecare_messages.detail(
        db, _id(params.get("id")), actor=_id(params.get("actor")), allowed_projects=ctx.allowed)}


def _read_tasks(db, params, ctx):
    actor = _id(params.get("actor"))
    scoped_patients = None
    scoped_projects = None
    if params.get("scope") and params.get("scope") != "all":
        scope, scope_actor = homecare_scope.ledger_scope(params)
        rooms = ctx.mcs_patients()
        projects = {row["project_id"] for row in rooms if row.get("project_id") is not None}
        resolved = homecare_scope.scope_projects(
            db, scope, mcs_projects=projects, actor=scope_actor, rooms=rooms, allowed=ctx.allowed)
        scoped_patients = resolved["patients"]
        scoped_projects = resolved["projects"]
    return homecare_tasks.listing(
        db, actor=actor, view=params.get("view") or "mine", status=params.get("status") or "active",
        patient_id=_opt_int(params, "patient"), project_id=_opt_int(params, "project"),
        assignee_staff_id=params.get("assignee") or None,
        priority=params.get("priority") or None,
        due_bucket=params.get("due_bucket") or None,
        sort=params.get("sort") or "default",
        scoped_patients=scoped_patients, scoped_projects=scoped_projects,
        bookmarked_only=params.get("bookmarked") == "1",
        query=params.get("q", ""), limit=_opt_int(params, "limit") or 60,
        before=params.get("before") or None, overview=params.get("overview") == "1",
        allowed_projects=ctx.allowed)


def _read_task(db, params, ctx):
    return {"record": homecare_tasks.detail(
        db, _id(params.get("id")), actor=_id(params.get("actor")), allowed_projects=ctx.allowed)}


def _read_staff_security(db, params, ctx):
    actor = _id(params.get("actor"))
    target = _opt_int(params, "staff_id")
    records.require_actor(db, actor, admin=(target is None or target != actor))
    passkeys = homecare_passkeys.list_passkeys(db, staff_id=target)
    return {
        "devices": homecare_devices.list_devices_detail(db, staff_id=target),
        "passkeys": passkeys,
        "passkey_count": len(passkeys),
        "passkey_limit": homecare_passkeys.MAX_PASSKEYS,
        "sessions": homecare_devices.list_active_sessions(db, staff_id=target),
    }


def _read_staff_offboarding(db, params, ctx):
    # Deactivation preparation is an administrator task, like the audit log: the counts aggregate
    # one staff member's remaining visits, tasks and duties across every patient.
    actor = _id(params.get("actor"))
    records.require_actor(db, actor, admin=True)
    staff_id = _id(params.get("staff_id"))
    return records.staff_offboarding_summary(db, staff_id, registry=ctx.registry)


def _read_audit_log(db, params, ctx):
    actor = _id(params.get("actor"))
    records.require_actor(db, actor, admin=True)
    tab = params.get("tab") or "audit"
    # Reasons and output scopes may name patients. These office logs
    # have no complete patient binding with which to filter a page.
    if tab in ("audit", "output"):
        _require_office_wide(ctx)
    kind = params.get("kind") or None
    target_staff = _opt_int(params, "staff") if params.get("staff") not in (None, "") else _opt_int(params, "staff_id")
    start_day = params.get("from") or None
    end_day = params.get("to") or None
    day_range = params.get("range") or ""
    if day_range:
        parts = day_range.split("..", 1)
        if len(parts) != 2:
            raise ValueError("bad_request")
        start_day = parts[0] or None
        end_day = parts[1] or None
    raw_offset = params.get("offset")
    if raw_offset not in (None, "") and not (isinstance(raw_offset, str) and raw_offset.isascii()):
        raise ValueError("bad_request")
    offset = 0 if raw_offset in (None, "") else records.page_offset(params)
    raw_through = params.get("through")
    if raw_through in (None, ""):
        through = None
    elif isinstance(raw_through, str) and raw_through.isascii() and raw_through.isdigit():
        through = _id(raw_through)
    else:
        raise ValueError("bad_request")
    limit = _opt_int(params, "limit") or 50
    return homecare_history.audit_log(
        db, tab=tab, kind=kind, staff_id=target_staff,
        start_day=start_day, end_day=end_day, limit=limit, offset=offset, through=through,
        label=params.get("kind_label") or None, registry=ctx.registry,
    )


READS = {
    "stats": homecare_registry.read(_read_stats, subject="office"),
    "settings": homecare_registry.read(_read_settings, subject="reference"),
    "settings-history": homecare_registry.read(_read_settings_history, subject="reference"),
    "inference-purposes": homecare_registry.read(inference_runs.purposes, subject="reference"),
    "inference-run": homecare_registry.read(inference_runs.read, subject="patient", actor="required"),
    "map-status": homecare_registry.read(_read_map_status, subject="office", actor="required"),
    "recipient-schedule": homecare_registry.read(_read_recipient_schedule, subject="office"),
    "meetings": homecare_registry.read(_read_meetings, subject="patient"),
    "office-board": homecare_registry.read(_read_office_board, subject="office"),
    "online-meetings": homecare_registry.read(_read_online_meetings, subject="patient"),
    "notice-drafts": homecare_registry.read(_read_notice_drafts, subject="patient"),
    "reply-drafts": homecare_registry.read(_read_reply_drafts, subject="patient"),
    "monthly-review": homecare_registry.read(_read_monthly_review, subject="office"),
    "assignment-proposals": homecare_registry.read(_read_assignment_proposals, subject="office"),
    "route-table": homecare_registry.read(_read_route_table, subject="office"),
    "sites": homecare_registry.read(_read_sites, subject="office"),
    "cover-proposals": homecare_registry.read(_read_cover_proposals, subject="office"),
    "absence-proposals": homecare_registry.read(_read_absence_proposals, subject="patient"),
    "round-outcomes": homecare_registry.read(_read_round_outcomes, subject="patient"),
    "round-outcome-trail": homecare_registry.read(_read_round_outcome_trail, subject="patient"),
    "sheet-issue": homecare_registry.read(_read_sheet_issue, subject="patient"),
    "sheet-issues": homecare_registry.read(_read_sheet_issues, subject="office"),
    "sheet-unconfirmed": homecare_registry.read(_read_sheet_unconfirmed, subject="office"),
    "sheet-line-versions": homecare_registry.read(_read_sheet_line_versions, subject="patient"),
    "partners": homecare_registry.read(_read_partners, subject="office"),
    "partner-overview": homecare_registry.read(_read_partner_overview, subject="office"),
    "meeting-inquiries": homecare_registry.read(_read_meeting_inquiries, subject="patient"),
    "meeting-inquiry-history": homecare_registry.read(_read_meeting_inquiry_history, subject="patient"),
    "meetings-on": homecare_registry.read(_read_meetings_on, subject="office"),
    "suggestions": homecare_registry.read(_read_suggestions, subject="office"),
    "external-visits": homecare_registry.read(_read_external_visits, subject="patient"),
    "external-visit-occurrences": homecare_registry.read(_read_external_visit_occurrences, subject="patient"),
    "patient-preferences": homecare_registry.read(_read_patient_preferences, subject="patient"),
    "urgent-staffing": homecare_registry.read(_read_urgent_staffing, subject="office"),
    "organizations": homecare_registry.read(_read_organizations, subject="office"),
    "organization": homecare_registry.read(_read_organization, subject="office"),
    "patient-organizations": homecare_registry.read(_read_patient_organizations, subject="patient"),
    "team": homecare_registry.read(_read_team, subject="office"),
    "professional-roles": homecare_registry.read(_read_professional_roles, subject="office"),
    "professional-directory": homecare_registry.read(_read_professional_directory, subject="office"),
    "professional-candidates": homecare_registry.read(_read_professional_candidates, subject="self"),
    "handover-changed": homecare_registry.read(_read_handover_changed, subject="office"),
    "recipient-schedule-stale": homecare_registry.read(_read_recipient_schedule_stale, subject="office"),
    "free-slots": homecare_registry.read(_read_free_slots, subject="reference"),
    "visit-move-preview": homecare_registry.read(_read_visit_move_preview, subject="patient"),
    "visit-move-slots": homecare_registry.read(_read_visit_move_slots, subject="patient"),
    "schedule-checks": homecare_registry.read(_read_schedule_checks, subject="office"),
    "availability": homecare_registry.read(_read_availability, subject="reference"),
    "duties": homecare_registry.read(_read_duties, subject="office"),
    "shifts": homecare_registry.read(_read_shifts, subject="office"),
    "external-intakes": homecare_registry.read(_read_external_intakes, subject="office"),
    "import-status": homecare_registry.read(_read_import_status, subject="office"),
    "referrals": homecare_registry.read(_read_referrals, subject="office"),
    "building-counts": homecare_registry.read(_read_building_counts, subject="office"),
    "disasters": homecare_registry.read(_read_disasters, subject="office"),
    "disaster-roster": homecare_registry.read(_read_disaster_roster, subject="office"),
    "disaster-history": homecare_registry.read(_read_disaster_history, subject="office"),
    "office-monthly": homecare_registry.read(_read_office_monthly, subject="office"),
    "referral-handoff": homecare_registry.read(_read_referral_handoff, subject="office"),
    "duty-now": homecare_registry.read(_read_duty_now, subject="office"),
    "series": homecare_registry.read(_read_series, subject="patient"),
    "history/visit": homecare_registry.read(_read_history_visit, subject="patient"),
    "history/patient": homecare_registry.read(_read_history_patient, subject="patient"),
    "history/day": homecare_registry.read(_read_history_day, subject="office"),
    "history/batch": homecare_registry.read(_read_history_batch, subject="office"),
    "visit-carryovers": homecare_registry.read(_read_carryovers, subject="patient"),
    "visits": homecare_registry.read(_read_visits, subject="office"),
    "days": homecare_registry.read(_read_days, subject="office"),
    "sheet": homecare_registry.read(_read_sheet, subject="self"),
    "patient-workspace": homecare_registry.read(_read_patient_workspace, subject="self"),
    "sheet-brief": homecare_sheet.BRIEF,
    "sheet-timeline": homecare_registry.read(_read_sheet_timeline, subject="patient"),
    "sheet-post": homecare_registry.read(_read_sheet_post, subject="patient"),
    "meta": homecare_registry.read(_read_meta, subject="reference"),
    "staff": homecare_registry.read(_read_staff, subject="reference"),
    "identity-candidates": homecare_registry.read(_read_identity_candidates, subject="reference"),
    "facilities": homecare_registry.read(_read_facilities, subject="office"),
    "facility-candidates": homecare_registry.read(_read_facility_candidates, subject="office"),
    "schedule": homecare_registry.read(_read_schedule, subject="office"),
    "rounds": homecare_registry.read(_read_rounds, subject="office"),
    "round-candidates": homecare_registry.read(_read_round_candidates, subject="office"),
    "visit-batches": homecare_registry.read(_read_visit_batches, subject="office"),
    "absence-visits": homecare_registry.read(_read_absence_visits, subject="patient"),
    "visit-batch": homecare_registry.read(_read_visit_batch, subject="office"),
    "scope": homecare_registry.read(_read_scope, subject="self"),
    "mcs-context": homecare_registry.read(_read_mcs_context, subject="self"),
    "followup-marks": homecare_registry.read(_read_followup_marks, subject="reference"),
    "participation": homecare_registry.read(_read_participation, subject="office"),
    "files": homecare_registry.read(_read_files, subject="patient"),
    "documents": homecare_registry.read(document_routes.read_list, subject="patient"),
    "document": homecare_registry.read(document_routes.read_one, subject="patient"),
    "document-review": homecare_registry.read(document_routes.read_review, subject="patient"),
    "document-version": homecare_registry.read(document_routes.read_version, subject="patient"),
    "document-versions": homecare_registry.read(document_routes.read_versions, subject="patient"),
    "document-provisions": homecare_registry.read(document_routes.read_provisions, subject="patient"),
    "audio-consent": homecare_registry.read(audio_routes.read_consent, subject="patient"),
    "audio-diarization-consent": homecare_registry.read(audio_routes.read_diarization_consent, subject="patient"),
    "audio-status": homecare_registry.read(audio_routes.read_status, subject="patient"),
    "audio-stop-summary": homecare_registry.read(audio_routes.read_stop_summary, subject="patient"),
    "audio-recordings": homecare_registry.read(audio_routes.read_recordings, subject="office"),
    "audio-recording": homecare_registry.read(audio_routes.read_recording_detail, subject="patient"),
    "notices": homecare_registry.read(_read_notices, subject="office"),
    "patients": homecare_registry.read(_read_patients, subject="self"),
    "patient": homecare_registry.read(_read_patient, subject="self"),
    "patient-profile-fields": homecare_registry.read(_read_profile_fields, subject="reference"),
    "linked": homecare_registry.read(_read_linked, subject="self"),
    "sendable-rooms": homecare_registry.read(_read_sendable_rooms, subject="patient"),
    "link-candidates": homecare_registry.read(_read_link_candidates, subject="self"),
    "notifications": homecare_registry.read(_read_notifications, subject="office"),
    "notifications.poll": homecare_registry.read(_read_notifications_poll, subject="office"),
    "notification-prefs": homecare_registry.read(_read_notification_prefs, subject="reference"),
    "handover": homecare_registry.read(_read_handover, subject="office"),
    "patient-collab": homecare_registry.read(_read_patient_collab, subject="self"),
    "messages": homecare_registry.read(_read_messages, subject="self"),
    "message": homecare_registry.read(_read_message, subject="self"),
    "tasks": homecare_registry.read(_read_tasks, subject="self"),
    "task": homecare_registry.read(_read_task, subject="self"),
    "staff-security": homecare_registry.read(_read_staff_security, subject="reference"),
    "staff-offboarding": homecare_registry.read(_read_staff_offboarding, subject="office"),
    "audit-log": homecare_registry.read(_read_audit_log, subject="office"),
}



def _link_kind(project, allowed, scope):
    """The link kind for an allowed, in-scope MCS room."""
    if allowed is not None and project not in allowed or project not in scope:
        raise ValueError("project_not_allowed")
    return "facility_group" if scope[project].get("project_type") == "group" else "patient_room"


def _room_preview(db, scope, project, kind, ids, *, heads=None):
    """Pin the selected source and every room covered by the staff decision."""
    if any(pid not in scope for pid in ids):
        raise ValueError("project_not_allowed")
    name = links.channel_name(scope, ids)
    sources = [(pid, scope[pid].get("project_type"), scope[pid].get("patient_name"), scope[pid].get("karte_id"))
               for pid in ids]
    # A link followed by an unlink also invalidates a pending decision, even for a different patient.
    if heads is None:
        heads = links.room_history_heads(db, projects=ids)
    key = json.dumps([project, kind, sources, [heads.get(pid) for pid in ids]]).encode()
    return {"kind": kind, "patient_name": name, "revision": hashlib.sha256(key).hexdigest(),
            **({"project_ids": ids} if len(ids) > 1 else {})}


def _check_link(db, project, scope, allowed, request, *, index=None):
    """Check both single and batch confirmations inside the link transaction."""
    kind = _link_kind(project, allowed, scope)
    ids = _check_channel_scope(db, project, allowed)
    rooms = patient_channels.related(scope, ids, index=index)
    links.require_available(db, ids, rooms=rooms)
    preview = _room_preview(db, scope, project, kind, ids)
    if "expected_room" in request and request["expected_room"] != preview["revision"]:
        raise homecare_store.Conflict("version_conflict")
    return kind, ids if "expected_room" in request else (), rooms


def _check_channel_scope(db, project, allowed):
    ids = links.channel_projects(db, project)
    if allowed is not None and not set(ids).issubset(allowed):
        raise ValueError("project_not_allowed")
    return ids


def _visit_warnings(db, ctx, event):
    """Planned visits of the same staff member that a saved blocking event overlaps, as warnings."""
    patients = links.in_scope_patient_ids(db, ctx.allowed)
    return [{"code": "visit_overlap", "visit_id": row["visit_id"], "start_time": row["start_time"],
             "label": ctx.registry.visit_kind_label(row["kind"]), "title": row["patient_name"],
             **({"visit_date": row["visit_date"]} if row["visit_date"] != event["event_date"] else {})}
            for row in homecare_schedule.event_conflicts(db, ctx.registry, event, patients=patients)]


def _round_answer(db, registry, record):
    """A round write's answer: the record and, like visit writes, warnings about the staff and the residents' day."""
    as_visit = {"status": record["status"], "staff_id": record["staff_id"], "visit_date": record["round_date"],
                "start_time": record["start_time"], "round_id": record["round_id"]}
    return {"record": record,
            "warnings": homecare_schedule.event_warnings(db, registry, as_visit, check_visits=True)
            + homecare_rounds.other_visits(db, record)}



def _ending_contacts(write_op):
    """After a saved write, end the contacts whose notice it made disappear (#655). What the write saved stands even
    when this fails; the next write tries again."""
    @functools.wraps(write_op)
    def run(db, op, body, *, registry, allowed, **context):
        answer = write_op(db, op, body, registry=registry, allowed=allowed, **context)
        try:
            homecare_contacts.settle(db, registry, actor=body.get("actor"),
                                     patients=links.in_scope_patient_ids(db, allowed))
        except (OSError, sqlite3.Error, ValueError):
            pass
        return answer
    return run


@_module_errors
@_ending_contacts
def write(db, op, body, *, registry, allowed, mcs_patients=_empty_list, route_settings=None, followup_items=_no_items,
          actor_context=None, room_posts=None, professional_posts=None, sheet_reader=None, map_downloads=None, inference_runs=None,
          care_events=None):
    """POST api/hc/<op>; the body names its actor, and updates carry the version they edit.

    A new link must name an MCS room in the current snapshot and scope; an unlink only needs the scope, so a
    link to a room that has since left the snapshot can still be corrected.
    """
    if not isinstance(body, dict):
        raise ValueError("bad_request")
    level = launch_level(db, registry, actor_context)
    spec = WRITES.get(op)
    if spec is not None:
        used_receipt = homecare_write_requests.uses_key(op, body)
        ctx = homecare_registry.context(registry=registry, allowed=allowed, mcs_patients=mcs_patients,
                                        map_downloads=map_downloads, inference_runs=inference_runs,
                                        route_settings=route_settings, followup_items=followup_items,
                                        actor_context=actor_context, room_posts=room_posts, sheet_reader=sheet_reader,
                                        professional_posts=professional_posts, care_events=care_events,
                                        used_receipt=used_receipt, now=time.time())

        scoped = allowed is not None and op not in _LINK_WRITES

        def handle(clean):
            # Inside a request key's ``once`` this runs only for a new request, so a refusal here leaves the key
            # unused; a replay is checked against the scope the create was validated under instead.
            if scoped:
                _require_write_scope(db, op, clean, allowed)
            return spec["handler"](db, clean, op, ctx)

        def run():
            if homecare_write_requests.uses_key(op, body):
                return homecare_write_requests.once(db, op, body, handle,
                                                    staff_id=(actor_context or {}).get("staff_id"), allowed=allowed)
            return handle(body)

        with homecare_auth.bounded(level), ExitStack() as preparation:
            homecare_auth.require_level(spec["level"])
            if op in ("audio.start", "audio.stop", "audio.transcribe"):
                if op == "audio.stop":
                    ctx.stop_received_at = time.time()
                # 制限起動の取引を開く前にモデルの照合を済ませ、書込み時は handle で範囲を再確認する。
                if scoped:
                    _require_write_scope(db, op, body, allowed)
                import homecare_audio_pipeline
                preparation.enter_context(homecare_audio_pipeline.prepare_intake(db))
            # A saved call receipt bypasses the write handler. Recheck its operator inside the
            # same transaction even when this launch has access to all rooms.
            if not spec["transactional"] or (not scoped and op != "contact.topics"):
                return run()
            # A restricted launch checks the scope in the write's own transaction; the handler's transaction
            # joins it, so an unlink committed between the check and the write cannot let the write reach that
            # patient. The saved record's own patients are checked last, in the same transaction.
            with transaction(db):
                if op == "contact.topics" and "request_key" in body:
                    homecare_contact_topics.require_operator(db, actor_context, body.get("actor"), registry)
                answer = run()
                if scoped and op not in _NEW_PATIENT_WRITES:
                    _require_answer_scope(db, answer, allowed)
                return answer
    entry = _write_declaration(registry, op)
    module, _, sub_op = op.partition("/")
    with homecare_auth.bounded(level):
        homecare_auth.require_level(entry["level"])
        routes = homecare_registry.module_routes(registry.module(module).api)
        return homecare_scope.write_module(routes, db, sub_op, body, actor=body.get("actor"), registry=registry,
                                           staff_id=(actor_context or {}).get("staff_id"), allowed=allowed,
                                           actor_context=actor_context, care_events=care_events)


def _write_declaration(registry, op):
    """The declaration of one write: the core's, or a module's for ``module/op``. An op nobody declared has no level
    to check, so it never runs (#457)."""
    module, _, sub_op = op.partition("/")
    entry = getattr(registry.module(module).api, "WRITES", {}).get(sub_op) if sub_op else WRITES.get(op)
    if entry is None:
        raise ValueError("bad_request")
    return entry


# ---- write-side launch scope (#1206): no core write reaches a patient outside the launch scope ----

# The linking workflow names a patient that is not yet inside any room of the scope; its handlers answer
# the scope themselves (the room must be inside it), like the reads' ``subject="self"`` routes.
_LINK_WRITES = frozenset({"link", "unlink", "link.bulk"})

# A new patient may have no room. Intake checks the selected channel inside the create transaction.
_NEW_PATIENT_WRITES = frozenset({"patient.create"})

# Reusable row_refs for write declarations. The dispatcher indexes them after registration.
# The table and column in each (key, table, column, nested) tuple are fixed by the server.
_MEETING = (("id", "patient_meetings", "meeting_id", False),)
_SUGGESTION = (("id", "suggestions", "suggestion_id", False),)
_CONDITION = (("id", "patient_conditions", "condition_id", False),)
_ALLERGY = (("id", "patient_allergies", "allergy_id", False),)
_KEYPERSON = (("id", "patient_keypersons", "keyperson_id", False),)
_ROUND = (("id", "visits", "round_id", False),)
_ABSENCE = (("id", "patient_absences", "absence_id", False),)
_RESIDENCY = (("id", "patient_residencies", "residency_id", False),)
_SERIES = (("id", "visit_series", "series_id", False),)
_DOCUMENT = (("id", "documents", "document_id", False),)
_AUDIO_TARGET = (("visit", "visits", "visit_id", False), ("meeting", "patient_meetings", "meeting_id", False))
_AUDIO_VISIT = (("visit", "visits", "visit_id", False),)

# Every other op names its patient directly (``patient``/``patient_id``/``patient_ids`` in the body or its
# ``values``), answers its own scope (schedule documents, notifications, check decisions, and messages and tasks named
# by id, which resolve through the same room-and-patient scope as their lists and answer ``not_found``) or
# touches no patient at all (staff, sessions, settings, facilities and organizations). The list is exhaustive so that a new op has to
# be placed in one of the three groups.
_DIRECT_OR_NO_PATIENT_WRITES = frozenset({
    "meeting.create", "visit-suggestions.generate", "suggestion.propose", "visit-proposal.confirm",
    "route.map", "route.location", "route.location.save", "route.candidates", "route.suggest", "route.apply", "route.trial",
    "inference.start", "inference.cancel",
    "map.download", "map.cancel", "map.restore", "route.background",
    "visit-proposal.preview",
    "external-visit.create", "patient-preferences.update", "organization.create", "organization.update",
    "organization-contact.create", "organization-contact.update", "patient-organization.link",
    "patient-professional.link", "patient-professional.end", "patient-professional.review", "monthly-review.mark", "handover.record",
    "handover.reverse", "recipient-schedule.issue", "check.dismiss", "check.restore", "statistics.favorite",
    "availability.update", "series.create", "settings.update", "route.plan", "facility.create", "facility.update",
    "facility.import", "facility-unit.create", "unit.update", "facility-contact.create", "facility-contact.update",
    "round.create", "absence.start", "residency.start", "followup.mark", "condition.create", "allergy.create",
    "allergy.none", "keyperson.create", "keyperson.reorder", "notice.ack", "visit.create", "output",
    "staff-event.create", "staff-event.update", "staff-event.delete", "staff.create", "patient.create",
    "staff.update", "identity.create", "identity.end", "duty.create", "duty.end", "session.signout",
    "duty-assignment.create", "duty-assignment.update", "duty-assignment.end",
    "duty-kind.create", "duty-kind.update", "duty-kind.end", "duty-swap.request", "duty-swap.decide",
    "shift.set", "shift.clear", "shift-kind.create", "shift-kind.update", "shift-kind.end", "shift-kind.seed",
    "external-intake.record", "external-id.confirm", "external-id.unlink", "external-intake.dismiss",
    "session.revoke_staff", "session.revoke", "passkey.revoke", "team.assign", "notification.read",
    "notification.mark-unread", "notification.read-all", "notification.dismiss", "notification.undismiss",
    "notification.snooze", "notification.snooze-ack", "bookmark.toggle", "notification-prefs.update",
    "message.create", "message.update", "message.react", "message.resolve", "message.ack", "message.pin",
    "message.archive", "task.create", "task.update", "task.toggle-check", "task.comment", "task.bulk-update",
    "audio-consent.record", "audio-consent.revoke",
    "audio-diarization-consent.record", "audio-diarization-consent.revoke",
    # 文書の並びを指す。範囲は経路が1件ずつ確かめる（document_routes.write_output_bundle）。
    "document.output-bundle",
})


def _require_write_scope(db, op, body, allowed):
    """Refuse a core write whose target patient is outside the launch scope with ``project_not_allowed``."""
    links.require_write_scope(db, allowed, body, _WRITE_ROW_REFS.get(op, ()))
    values = body.get("values") if isinstance(body, dict) else None
    residents = values.get("residents") if op == "facility.import" and isinstance(values, dict) else None
    if isinstance(residents, list):
        # A facility import places each listed resident; every one of them must be inside the scope.
        links.require_write_scope(db, allowed, {"patient_ids": [item.get("patient_id") for item in residents
                                                                if isinstance(item, dict)]})


def _require_answer_scope(db, answer, allowed):
    """The saved record's own patients must be in scope too: a create whose patient the domain derives (the
    residents a round picks) cannot reach past the scope. Runs in the write's transaction, so a refusal
    rolls the write back."""
    record = answer.get("record") if isinstance(answer, dict) else None
    if not isinstance(record, dict):
        return
    links.require_patient_scope(db, record.get("patient_id"), allowed)
    children = record.get("visits")
    if isinstance(children, list):
        _require_patients_in_scope(db, [visit.get("patient_id") for visit in children if isinstance(visit, dict)],
                                   allowed)


# ---- write op handlers: one function per op, gathered in WRITES below (#933) ----

def _write_meeting_create(db, body, op, ctx):
    actor = body.get("actor")
    if not isinstance(body.get("values"), dict):
        raise records.InvalidFields(["values"])
    values = body["values"].copy()
    patient = body.get("patient") or values.pop("patient", None) or values.pop("patient_id", None)
    with transaction(db):
        created = meetings.create_tx(db, ctx.registry, _id(patient), values, actor=actor)
    return {"record": created}


def _write_meeting_update(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        updated = meetings.update_tx(db, ctx.registry, _id(body.get("id")), body.get("values"),
                                     expected_version=body.get("expected_version"), actor=actor)
    return {"record": updated}


def _write_meeting_transfer_discharge(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        result = meetings.transfer_discharge_tx(db, _id(body.get("id")),
                                                expected_version=body.get("expected_version"), actor=actor,
                                                expected_hospital=body.get("expected_hospital"))
    return result


def _write_meeting_transfer_first_visit(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        result = meetings.transfer_first_visit_tx(db, ctx.registry, _id(body.get("id")), body.get("values") or {},
                                                  expected_version=body.get("expected_version"), actor=actor,
                                                  expected_visits=body.get("expected_visits"))
        warnings = homecare_schedule.planned_visit_warnings(
            db, ctx.registry, result["visit"], position_patient_ids=links.in_scope_patient_ids(db, ctx.allowed))
        return {**result, "warnings": warnings}


def _write_meeting_answer_document(db, body, op, ctx):
    actor = body.get("actor")
    return {"document": meetings.issue_answer_document(db, _id(body.get("id")), actor=actor, registry=ctx.registry,
                                                         expected_version=body.get("expected_version"))}


def _write_visit_suggestions_generate(db, body, op, ctx):
    actor = body.get("actor")
    if ctx.room_posts is None:
        raise ValueError("route_unavailable")
    records.require_actor(db, actor)
    upto = body.get("upto_day") or visits.site_today()
    if not records.calendar_date(upto):
        raise records.InvalidFields(["upto_day"])

    def in_scope():
        return links.compose_scope(links.in_scope_patient_ids(db, ctx.allowed),
                                   homecare_scope.visit_filter(db, body.get("scope", "all"), actor=actor))

    observed = absence_suggestions.observe(db, ctx.care_events, upto_day=upto, post_days=body.get("post_days"),
                                           patient_ids=in_scope(), allowed=ctx.allowed)
    with transaction(db):
        patients = in_scope()
        result = post_suggestions.generate(db, ctx.registry, upto_day=upto, room_posts=ctx.room_posts,
                                           actor=actor, patient_ids=patients, allowed=ctx.allowed)
        return {**result, "absences": absence_suggestions.generate(
            db, observed, upto_day=upto, actor=actor, patient_ids=patients, allowed=ctx.allowed)}


def _check_suggestion_patient(db, body, actor, row, allowed):
    records.require_actor(db, actor)
    if allowed is not None:
        evidence = json.loads(row["evidence_json"])
        project = evidence.get("project_id") if isinstance(evidence, dict) else None
        if project is not None and (type(project) is not int or project not in allowed):
            raise homecare_store.Conflict("version_conflict")
    patient = row["patient_id"]
    # 候補の患者も起動範囲の中だけ（#1206）。表示フィルタ（all/mine/施設）の検査も続けて行う
    _check_proposal_scope(db, body, [patient], allowed)
    if body.get("patient_version") is not None:
        current = db.execute("SELECT version FROM patients WHERE patient_id=?", (patient,)).fetchone()
        if not current or current["version"] != body["patient_version"]:
            raise homecare_store.Conflict("version_conflict")


def _write_suggestion_accept(db, body, op, ctx):
    actor = body.get("actor")
    # 採用: 候補の {op, body} を人が確かめて直した値で、同じ入口・同じ取引で実行する。
    # 資格・版・項目の検査は書込みの側の検査がそのまま効く。権限の表を候補の側に別に持たない。
    row = db.execute("SELECT * FROM suggestions WHERE suggestion_id=?", (_id(body.get("id")),)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["status"] != "pending":
        raise homecare_store.Conflict("already_decided")
    if row["version"] != body.get("expected_version"):
        raise homecare_store.Conflict("version_conflict")
    payload = json.loads(row["payload_json"])
    if not isinstance(payload, dict) or not isinstance(payload.get("body"), dict):
        raise ValueError("invalid_fields")
    target_op, target_body = payload.get("op"), dict(payload["body"])
    if not isinstance(target_op, str) or not target_op or target_op.startswith("suggestion."):
        raise ValueError("invalid_fields")
    # 採用は1つの取引の中で実行する。取引の外で働く操作（生成・地図・経路・職種の下見など）は採用できない。
    if not _write_declaration(ctx.registry, target_op).get("transactional", True):
        raise ValueError("invalid_fields")
    overrides = body.get("overrides")
    if isinstance(overrides, dict):
        target_body.update(overrides)
    target_body["actor"] = actor
    with transaction(db):
        _check_suggestion_patient(db, body, actor, row, ctx.allowed)
        suggestions.check_adoption(db, row, payload, target_op, target_body, allowed=ctx.allowed,
                                   care_events=ctx.care_events)
        result = write(db, target_op, target_body, registry=ctx.registry, allowed=ctx.allowed,
                       mcs_patients=ctx.mcs_patients, route_settings=ctx.route_settings,
                       followup_items=ctx.followup_items, actor_context=ctx.actor_context)
        reference = {"op": target_op}
        record = result.get("record") if isinstance(result, dict) else None
        if isinstance(record, dict):
            reference["ids"] = {key: value for key, value in record.items() if key.endswith("_id") or key == "id"}
        decided = suggestions.decide_tx(db, row["suggestion_id"], "adopted",
                                        expected_version=row["version"], actor=actor,
                                        adopted_record=reference)
        homecare_store.audit(db, actor, "suggestion.accept", row["suggestion_id"], None,
                             {"op": target_op, "reference": reference})
    return {"record": decided, "result": result}


def _write_suggestion_reject(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        row = db.execute("SELECT patient_id,evidence_json FROM suggestions WHERE suggestion_id=?",
                         (_id(body.get("id")),)).fetchone()
        if row is None:
            raise ValueError("not_found")
        _check_suggestion_patient(db, body, actor, row, ctx.allowed)
        decided = suggestions.decide_tx(db, _id(body.get("id")), "rejected",
                                        expected_version=body.get("expected_version"), actor=actor,
                                        reason=body.get("reason") or "", note=body.get("note") or "")
        homecare_store.audit(db, actor, "suggestion.reject", _id(body.get("id")), None,
              {"reason": body.get("reason") or ""})
    return {"record": decided}


def _write_suggestion_propose(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        made = suggestions.propose_tx(db, body.get("kind") or "", body.get("patient_id"),
                                      body.get("payload"), body.get("evidence"),
                                      body.get("dedupe_key") or "", mechanism=suggestions.MANUAL, actor=actor)
    return {"record": made["record"], "reused": made["reused"]}


def _preview_visit_proposal(db, body, op, ctx):
    actor = body.get("actor")
    ids = body.get("patient_ids")
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 100 or not all(positive(pid) for pid in ids)
            or not isinstance(body.get("kind"), str)):
        raise ValueError("bad_request")
    with transaction(db):
        homecare_visit_map.require_access(db, ctx.registry, actor)
        _check_proposal_scope(db, body, ids, ctx.allowed)
        origin = homecare_locations.optional_coordinates(body.get("origin_lat"), body.get("origin_lon"))
        if origin is None:
            base = homecare_visit_map.origin(db, ctx.registry, ctx.route_settings)
            origin = base[::-1] if base else None
        result = proposals.propose(db, ctx.registry, body.get("day"), ids, _id(body.get("staff")), body["kind"],
                                   depart_time=body.get("depart_time", "09:00"), origin=origin,
                                   minutes=body.get("minutes"))
        homecare_store.audit(db, actor, op, actor, None, {"patients": len(ids)})
    return {"proposal": result}


def _write_visit_proposal_confirm(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        homecare_visit_map.require_access(db, ctx.registry, actor)
        proposal = body.get("proposal")
        if body.get("scope", "all") != "all" or ctx.allowed is not None:
            if not isinstance(proposal, dict) or not isinstance(proposal.get("items"), list):
                raise records.InvalidFields(["items"])
            # 提案のどの患者も起動範囲の中だけ（#1206）。表示フィルタの検査も続けて行う
            _check_proposal_scope(db, dict(body, day=proposal.get("day")), [_id(item.get("patient_id")) for item in proposal["items"]
                                             if isinstance(item, dict)], ctx.allowed)
        written = proposals.confirm_tx(db, ctx.registry, proposal, actor=actor,
                                       request_key=body.get("request_key"))
    return {"batch": written["batch"], "visits": written["visits"]}


def _write_external_visit_create(db, body, op, ctx):
    actor = body.get("actor")
    values = body.get("values")
    with transaction(db):
        if ctx.allowed is not None and isinstance(values, dict) and values.get("patient_id") is None:
            _require_facility_scope(db, values.get("facility_id"), ctx.allowed)
        created = external.create_tx(db, ctx.registry, values, actor=actor)
    return {"record": created}


def _write_external_visit_update(db, body, op, ctx):
    actor = body.get("actor")
    values = body.get("values")
    with transaction(db):
        if ctx.allowed is not None:
            before = external.get(db, _id(body.get("id")))
            if before["patient_id"] is None:
                _require_facility_scope(db, before["facility_id"], ctx.allowed)
            if isinstance(values, dict) and values.get("patient_id", before["patient_id"]) is None:
                target = values.get("facility_id", before["facility_id"])
                if before["patient_id"] is not None or target != before["facility_id"]:
                    _require_facility_scope(db, target, ctx.allowed)
        updated = external.update_tx(db, ctx.registry, _id(body.get("id")), values,
                                     expected_version=body.get("expected_version"), actor=actor,
                                     context_patient=_id(body["patient"]) if "patient" in body else None)
    return {"record": updated}


def _write_patient_preferences_update(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        patient_id = _id(body.get("patient"))
        homecare_preferences.set_tx(db, patient_id, body.get("values"),
                                    expected_version=body.get("expected_version"), actor=actor)
        preferences = homecare_preferences.of_patient(db, patient_id)
    return {"done": True, "record": preferences}


def _write_organization_create(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_organizations.create(db, body.get("values"), actor=actor)}


def _write_organization_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_organizations.update(
        db, _id(body.get("id")), body.get("values"),
        expected_version=body.get("expected_version"), actor=actor)}


def _write_organization_contact_create(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": homecare_organizations.add_contact_tx(db, body.get("values"), actor=actor)}


def _write_organization_contact_update(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": homecare_organizations.update_contact_tx(
            db, _id(body.get("id")), body.get("values"),
            expected_version=body.get("expected_version"), actor=actor)}


def _write_patient_professional(db, body, op, ctx):
    patient = _id(body.get("patient"))
    if op == "patient-professional.review":
        from homecare_team_review import write
        return write(db, body, allowed=ctx.allowed, observe=ctx.professional_posts)
    if op == "patient-professional.link":
        return {"record": homecare_professionals.link(db, patient, body.get("revision"), actor=body.get("actor"),
                                                       replace_previous=body.get("replace_previous", False),
                                                       allowed=ctx.allowed, observe=ctx.professional_posts)}
    homecare_professionals.end(db, patient, _id(body.get("id")), actor=body.get("actor"), allowed=ctx.allowed,
                               observe=ctx.professional_posts, source_revision=body.get("source_revision"))
    return {"done": True}


def _write_patient_organization_link(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": homecare_organizations.link_tx(db, body.get("values"), actor=actor)}


def _write_patient_organization_end(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        homecare_organizations.end_link_tx(db, _id(body.get("id")), body.get("ended_on") or "",
                                           expected_version=body.get("expected_version"), actor=actor)
    return {"done": True}


def _write_monthly_review_mark(db, body, op, ctx):
    _require_office_wide(ctx)
    actor = body.get("actor")
    with transaction(db):
        month = body.get("month") or ""
        review = homecare_monthly.review(db, ctx.registry, month)
        if body.get("hash") != review["hash"] or body.get("expected_preview", review["revision"]) != review["revision"]:
            raise homecare_store.Conflict("version_conflict")
        homecare_monthly.mark_reviewed(db, month, review["hash"], actor=actor)
    return {"done": True}


def _write_handover_record(db, body, op, ctx):
    actor = body.get("actor")
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    # The visibility check and the document operation share one snapshot: a link change cannot slip
    # between them and leave an out-of-scope row in the confirmed schedule (#1206).
    with transaction(db):
        homecare_recipient_schedules.require_full_view(
            db, ctx.registry, values.get("recipient_type"), values.get("recipient_id"), values.get("month"), ctx.allowed)
        return {"record": homecare_handovers.record(db, ctx.registry, body.get("values"), actor=actor,
                                                    expected=body.get("expected_preview"), scope=body.get("scope", "all"))}


def _write_handover_reverse(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        row = db.execute("SELECT recipient_type,recipient_id,month FROM schedule_handovers WHERE handover_id=?",
                         (_id(body.get("id")),)).fetchone()
        if row is None and ctx.allowed is not None:
            raise ValueError("project_not_allowed")  # the same answer as a schedule outside the scope (#1206)
        if row is not None:
            homecare_recipient_schedules.require_full_view(
                db, ctx.registry, row["recipient_type"], row["recipient_id"], row["month"], ctx.allowed)
        return {"record": homecare_handovers.reverse(db, _id(body.get("id")), actor=actor, registry=ctx.registry,
                                                     expected=body.get("expected_preview"), scope=body.get("scope", "all"))}


def _write_recipient_schedule_issue(db, body, op, ctx):
    actor = body.get("actor")
    recipient_type = body.get("recipient_type") or ""
    month = body.get("month") or ""
    if recipient_type not in ("patient", "facility", "organization") or not records.calendar_month(month):
        raise ValueError("bad_request")
    # The visibility check and the document generation share one snapshot (#1206).
    with transaction(db):
        homecare_recipient_schedules.require_full_view(
            db, ctx.registry, recipient_type, body.get("recipient_id"), month, ctx.allowed)
        return {"issued": homecare_recipient_schedules.issue(
            db, ctx.registry, recipient_type, _id(body.get("recipient_id")), month, actor=actor,
            expected=body.get("expected_preview"), scope=body.get("scope", "all"),
            expected_check=body.get("expected_check"), checked=body.get("checked"))}


def _write_check_decision(db, body, op, ctx):
    actor = body.get("actor")
    rule, key = body.get("rule") or "", body.get("target_key") or ""
    restore = op == "check.restore"
    with transaction(db):
        records.require_actor(db, actor)
        # Earlier clients sent just the rule, key and fingerprint. Period-based reviews
        # must still be in scope and match the exact schedule and decision that were shown.
        if any(field in body for field in ("start", "end", "scope", "review_version")):
            current = _read_schedule_checks(db, body, ctx)["check"]
            homecare_check_results.require_current(current, body, restore=restore)
        elif ctx.allowed is not None:
            # The key alone cannot show whose finding it is, so a room-limited launch refuses it before any lookup.
            raise ValueError("project_not_allowed")
        if restore:
            homecare_checks.restore(db, rule, key, actor=actor)
        else:
            homecare_checks.dismiss(db, rule, key, body.get("fingerprint") or "", note=body.get("note") or "", actor=actor)
    return {"done": True}

def _write_statistics_favorite(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        homecare_report_favorites.set(db, body.get("section"), body.get("favorite"), actor=actor)
    return {"done": True}


def _write_availability_update(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        homecare_availability.set_tx(db, _id(body.get("staff_id")), body.get("values"),
                                     expected_version=body.get("expected_version"), actor=actor)
    return {"record": {"staff_id": _id(body.get("staff_id"))}}


def _write_duty_assignment_create(db, body, op, ctx):
    actor = body.get("actor")
    if body.get("repeat"):
        return {"record": homecare_duty.create_repeat(db, body.get("values") or {}, actor=actor)}
    return {"record": homecare_duty.create(db, body.get("values") or {}, actor=actor)}


def _write_duty_assignment_update(db, body, op, ctx):
    return {"record": homecare_duty.update(db, _id(body.get("id")), body.get("values") or {},
                                           expected_version=body.get("expected_version"), actor=body.get("actor"))}


def _write_duty_assignment_end(db, body, op, ctx):
    return {"record": homecare_duty.end(db, _id(body.get("id")),
                                        expected_version=body.get("expected_version"), actor=body.get("actor"))}


def _write_duty_kind_create(db, body, op, ctx):
    return {"record": homecare_duty.create_kind(db, body.get("values") or {}, actor=body.get("actor"))}


def _write_duty_kind_update(db, body, op, ctx):
    return {"record": homecare_duty.update_kind(db, body.get("code"), body.get("values") or {},
                                                expected_version=body.get("expected_version"), actor=body.get("actor"))}


def _write_duty_kind_end(db, body, op, ctx):
    return {"record": homecare_duty.end_kind(db, body.get("code"),
                                             expected_version=body.get("expected_version"), actor=body.get("actor"))}


def _write_shift_set(db, body, op, ctx):
    with transaction(db):
        record = homecare_shifts.set_tx(db, _id(body.get("staff_id")), body.get("date"), body.get("values") or {},
                                        expected_version=body.get("expected_version"), actor=body.get("actor"))
    return {"record": record}


def _write_shift_clear(db, body, op, ctx):
    with transaction(db):
        homecare_shifts.clear_tx(db, _id(body.get("staff_id")), body.get("date"),
                                 expected_version=body.get("expected_version"), actor=body.get("actor"))
    return {"record": {"staff_id": _id(body.get("staff_id"))}}


def _write_shift_kind_create(db, body, op, ctx):
    return {"record": homecare_shifts.create_kind(db, body.get("values") or {}, actor=body.get("actor"))}


def _write_shift_kind_seed(db, body, op, ctx):
    return {"record": {"created": len(homecare_shifts.seed_default_kinds(db, actor=body.get("actor")))}}


def _write_shift_kind_update(db, body, op, ctx):
    return {"record": homecare_shifts.update_kind(db, body.get("code"), body.get("values") or {},
                                                  expected_version=body.get("expected_version"), actor=body.get("actor"))}


def _write_shift_kind_end(db, body, op, ctx):
    return {"record": homecare_shifts.end_kind(db, body.get("code"),
                                               expected_version=body.get("expected_version"), actor=body.get("actor"))}


def _write_external_intake_record(db, body, op, ctx):
    return {"record": homecare_external_ids.record_intake(db, body.get("values") or {}, actor=body.get("actor"))}


def _write_external_id_confirm(db, body, op, ctx):
    return {"record": homecare_external_ids.confirm(db, _id(body.get("intake_id")), _id(body.get("patient_id")),
                                                    expected_version=body.get("expected_version"),
                                                    actor=body.get("actor"), reason=body.get("reason") or "")}


def _write_external_id_unlink(db, body, op, ctx):
    return {"record": homecare_external_ids.unlink(db, _id(body.get("patient_id")), body.get("source") or "",
                                                   body.get("external_number") or "",
                                                   actor=body.get("actor"), reason=body.get("reason") or "")}


def _write_external_intake_dismiss(db, body, op, ctx):
    return {"record": homecare_external_ids.dismiss(db, _id(body.get("intake_id")),
                                                    expected_version=body.get("expected_version"),
                                                    actor=body.get("actor"), reason=body.get("reason") or "")}


def _write_duty_swap_request(db, body, op, ctx):
    return {"record": homecare_duty.request_swap(db, _id(body.get("duty_id")), _id(body.get("replacement_id")),
                                                 note=body.get("note") or "", actor=body.get("actor"))}


def _write_duty_swap_decide(db, body, op, ctx):
    return {"record": homecare_duty.decide_swap(db, _id(body.get("id")), bool(body.get("approve")),
                                                actor=body.get("actor"))}


def _write_series_create(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_series.create(db, ctx.registry, body.get("values"), actor=actor,
                                              allowed=ctx.allowed, expected_days=body.get("expected_days"))}


def _write_series_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_series.update(db, ctx.registry, _id(body.get("id")), body.get("values"),
                                             expected_version=body.get("expected_version"), actor=actor, allowed=ctx.allowed)}


def _write_series_stop(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_series.stop(db, ctx.registry, _id(body.get("id")),
                                           expected_version=body.get("expected_version"), actor=actor,
                                           allowed=ctx.allowed, expected_digest=body.get("expected_digest"))}


def _write_series_generate(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_series.generate(db, ctx.registry, _id(body.get("id")), actor=actor,
                                               allowed=ctx.allowed, expected_version=body.get("expected_version"),
                                               expected_days=body.get("expected_days"))}


def _write_settings_update(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        result = homecare_settings.update_tx(db, ctx.registry, actor, body.get("changes"), reason=body.get("reason"),
                                             **homecare_settings.write_rights(db, actor, ctx.actor_context))
    # After the save: a person who turned recording on after a hold has looked at the consents, so the held mark
    # becomes the count again now, not at the next read or purge. The save is already committed: a busy ledger or a
    # folder that cannot be written leaves the hold, and the periodic purge tries again.
    if not db.in_transaction and any(change["key"] == homecare_audio.ENABLED_KEY and change["value"] is True
                                     for change in body["changes"]):
        try:
            homecare_audio.release(db)
        except (sqlite3.Error, OSError):
            pass
    return result


def _write_map_update(db, body, op, ctx):
    if ctx.map_downloads is None:
        raise ValueError("route_unavailable")
    return ctx.map_downloads.change(db, body, op, ctx)


def _write_route_plan(db, body, op, ctx):
    actor = body.get("actor")
    # Local only. Points and any manual order stay in the authenticated request body.
    staff = body.get("staff")
    with homecare_visit_map.routing(db, ctx, actor) as (settings, _):
        return route.plan(db, settings, body.get("date"), actor=actor,
                          staff_id=None if staff in (None, "") else _id(staff),
                          patient_scope=body.get("patient_scope", "all"),
                          allowed=ctx.allowed, registry=ctx.registry, options=body.get("options"))


def _write_facility_create(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.create_facility(db, body.get("values"), actor=actor)}


def _write_facility_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.update_facility(db, _id(body.get("id")), body.get("values"),
                                                          expected_version=body.get("expected_version"), actor=actor)}


def _write_facility_import(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.import_candidates(db, body.get("values"), actor=actor, allowed=ctx.allowed)}


def _write_facility_unit_create(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.create_unit(db, body.get("values"), actor=actor)}


def _write_unit_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.update_unit(db, _id(body.get("id")), body.get("values"), actor=actor,
                                                      expected=body.get("expected"))}


def _write_facility_contact_create(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.create_contact(db, body.get("values"), actor=actor)}


def _write_facility_contact_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.update_contact(db, _id(body.get("id")), body.get("values"),
                                                         expected_version=body.get("expected_version"), actor=actor)}


def _write_referral_create(db, body, op, ctx):
    return {"record": homecare_referrals.create(db, body.get("values"), actor=body.get("actor"))}


def _write_site_create(db, body, op, ctx):
    return homecare_sites.create(db, body, actor=ctx.actor)


def _write_site_retire(db, body, op, ctx):
    return homecare_sites.retire(db, int(body["site"]), actor=ctx.actor)


def _write_site_assign_staff(db, body, op, ctx):
    return homecare_sites.assign_staff(db, int(body["staff"]), int(body["site"]), actor=ctx.actor)


def _write_site_unassign_staff(db, body, op, ctx):
    return homecare_sites.unassign_staff(db, int(body["staff"]), int(body["site"]), actor=ctx.actor)


def _write_site_assign_patient(db, body, op, ctx):
    site = body.get("site")
    return homecare_sites.assign_patient(db, int(body["patient"]), int(site) if site else None, actor=ctx.actor)


def _write_absence_proposal_propose(db, body, op, ctx):
    return homecare_absence_proposals.propose(db, int(body["patient"]), body, actor=ctx.actor)


def _write_absence_proposal_postpone(db, body, op, ctx):
    return homecare_absence_proposals.postpone(db, int(body["proposal"]), body,
                                               expected_version=body.get("expected_version"), actor=ctx.actor)


def _write_absence_proposal_withdraw(db, body, op, ctx):
    return homecare_absence_proposals.withdraw(db, int(body["proposal"]),
                                               expected_version=body.get("expected_version"), actor=ctx.actor)


def _write_absence_proposal_adopt(db, body, op, ctx):
    return homecare_absence_proposals.adopt(db, int(body["proposal"]),
                                            expected_version=body.get("expected_version"), actor=ctx.actor)


def _write_round_outcome_record(db, body, op, ctx):
    return homecare_round_outcomes.record(db, int(body["visit"]), body["outcome"],
                                          actor=ctx.actor, note=body.get("note") or "")


def _write_sheet_issue(db, body, op, ctx):
    return homecare_sheet_issues.issue(db, int(body["facility"]), body.get("lines") or [],
                                       on_date=body["on_date"], actor=ctx.actor)


def _write_sheet_line_confirm(db, body, op, ctx):
    return homecare_sheet_issues.confirm(db, int(body["sheet_line"]), actor=ctx.actor)


def _write_partner_visit_record(db, body, op, ctx):
    return homecare_partners.record(db, int(body["organization"]), body, actor=ctx.actor)


def _write_partner_visit_reverse(db, body, op, ctx):
    return homecare_partners.reverse(db, int(body["partner_visit"]), actor=ctx.actor)


def _write_meeting_inquiry_ask(db, body, op, ctx):
    return homecare_meeting_inquiries.ask(db, body["id"], body.get("values"), actor=body.get("actor"))


def _write_meeting_inquiry_revise(db, body, op, ctx):
    return homecare_meeting_inquiries.revise(db, body["id"], body.get("values"),
                                             expected_version=body.get("expected_version"), actor=body.get("actor"))


def _write_meeting_inquiry_answer(db, body, op, ctx):
    return homecare_meeting_inquiries.answer(db, body["id"], body.get("values"),
                                             expected_version=body.get("expected_version"), actor=body.get("actor"))


def _write_disaster_create(db, body, op, ctx):
    return homecare_disasters.create(db, body.get("values") or {}, actor=body.get("actor"))


def _write_disaster_end(db, body, op, ctx):
    return homecare_disasters.end(db, body["id"], ended_on=body.get("values", {}).get("ended_on"),
                                  expected_version=body.get("expected_version"), actor=body.get("actor"))


def _write_disaster_record(db, body, op, ctx):
    values = body.get("values") or {}
    return homecare_disasters.record(db, body["id"], int(values["patient_id"]), values["status"],
                                     reason=values.get("reason"), actor=body.get("actor"))


def _write_referral_update(db, body, op, ctx):
    return {"record": homecare_referrals.update(db, _id(body.get("id")), body.get("values"),
                                                expected_version=body.get("expected_version"), actor=body.get("actor"))}


def _write_referral_transition(db, body, op, ctx):
    return {"record": homecare_referrals.transition(
        db, _id(body.get("id")), body.get("to_stage"), on_date=body.get("on_date"),
        expected_version=body.get("expected_version"), actor=body.get("actor"),
        patient_id=body.get("patient_id"), decline_reason=body.get("decline_reason"))}


def _write_round_create(db, body, op, ctx):
    actor = body.get("actor")
    return homecare_rounds.create(
        db, ctx.registry, body.get("values"), actor=actor, allowed=ctx.allowed,
        expected_candidates=body.get("expected_candidates"), reply=_round_answer)


def _write_round_update(db, body, op, ctx):
    actor = body.get("actor")
    return homecare_rounds.update(
        db, ctx.registry, _id(body.get("id")), body.get("values"), expected_version=body.get("expected_version"),
        actor=actor, allowed=ctx.allowed, expected_digest=body.get("expected_digest"), reply=_round_answer)


def _write_round_add(db, body, op, ctx):
    actor = body.get("actor")
    return homecare_rounds.add(
        db, ctx.registry, _id(body.get("id")), body.get("values"), expected_version=body.get("expected_version"),
        actor=actor, allowed=ctx.allowed, expected_digest=body.get("expected_digest"),
        expected_candidates=body.get("expected_candidates"), reply=_round_answer)


def _write_round_complete(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_rounds.set_status(db, ctx.registry, _id(body.get("id")),
                                                 "done" if op == "round.complete" else "cancelled",
                                                 expected_version=body.get("expected_version"), actor=actor,
                                                 allowed=ctx.allowed, expected_digest=body.get("expected_digest"),
                                                 actuals=body.get("actuals"))}


def _write_absence_start(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_absences.create(db, body.get("values"), actor=actor)}


def _write_absence_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_absences.update(db, _id(body.get("id")), body.get("values"),
                                               expected_version=body.get("expected_version"), actor=actor)}


def _write_absence_end(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_absences.end(db, _id(body.get("id")), body.get("ended_on"),
                                            expected_version=body.get("expected_version"), actor=actor)}


def _write_absence_cancel_visits(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_absences.cancel_visits(
        db, ctx.registry, _id(body.get("id")), expected_digest=body.get("expected_digest"), actor=actor)}


def _write_visit_batch_revert(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_visit_batches.revert(db, ctx.registry, _id(body.get("id")), actor=actor,
                                                      expected_digest=body.get("expected_digest"))}


def _write_residency_start(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.start_residency(db, body.get("values"), actor=actor, allowed=ctx.allowed)}


def _write_residency_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.update_residency(db, _id(body.get("id")), body.get("values"),
                                                           expected_version=body.get("expected_version"), actor=actor, allowed=ctx.allowed)}


def _write_residency_end(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_facilities.end_residency(db, _id(body.get("id")), body.get("ended_on"),
                                                        expected_version=body.get("expected_version"), actor=actor, allowed=ctx.allowed)}


def _write_followup_mark(db, body, op, ctx):
    actor = body.get("actor")
    return {"mark": homecare_followups.mark(db, body.get("item"), body.get("action"), actor=actor,
                                             known_items=ctx.followup_items, note=body.get("note", ""))}


def _write_condition_create(db, body, op, ctx):
    actor = body.get("actor")
    values = dict(body.get("values") or {})
    patient = body.get("patient") or values.pop("patient_id", None)
    return {"record": homecare_conditions.create_condition(db, _id(patient), values, actor=actor)}


def _write_condition_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_conditions.update_condition(db, _id(body.get("id")), body.get("values"),
                                                           expected_version=body.get("expected_version"), actor=actor)}


def _write_condition_end(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_conditions.end_condition(db, _id(body.get("id")), body.get("ended_on"),
                                                        expected_version=body.get("expected_version"), actor=actor)}


def _write_condition_set_primary(db, body, op, ctx):
    actor = body.get("actor")
    target = body.get("id")
    return {"record": homecare_conditions.set_primary(db, _id(body.get("patient")),
                                                      None if target in (None, "") else _id(target), actor=actor,
                                                      expected_primary=body.get("expected_primary"),
                                                      expected_version=body.get("expected_version"))}


def _write_allergy_create(db, body, op, ctx):
    actor = body.get("actor")
    values = dict(body.get("values") or {})
    patient = body.get("patient") or values.pop("patient_id", None)
    return {"record": homecare_conditions.create_allergy(db, _id(patient), values, actor=actor,
                                                         expected_none=body.get("expected_none"))}


def _write_allergy_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_conditions.update_allergy(db, _id(body.get("id")), body.get("values"),
                                                         expected_version=body.get("expected_version"), actor=actor)}


def _write_allergy_end(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_conditions.end_allergy(db, _id(body.get("id")),
                                                      expected_version=body.get("expected_version"), actor=actor)}


def _write_allergy_none(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_conditions.record_none(db, _id(body.get("patient")), body.get("kind"),
                                                      body.get("confirmed_on"), body.get("note", ""), actor=actor,
                                                      expected_none=body.get("expected_none"))}


def _write_keyperson_create(db, body, op, ctx):
    actor = body.get("actor")
    values = dict(body.get("values") or {})
    patient = body.get("patient") or values.pop("patient_id", None)
    return {"record": homecare_keypersons.create(db, _id(patient), values, actor=actor)}


def _write_keyperson_update(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_keypersons.update(db, _id(body.get("id")), body.get("values"),
                                                 expected_version=body.get("expected_version"), actor=actor)}


def _write_keyperson_reorder(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_keypersons.reorder(db, _id(body.get("patient")), body.get("keypersons"), actor=actor,
                                                  expected_contacts=body.get("expected_contacts"))}


def _write_keyperson_deactivate(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_keypersons.deactivate(db, _id(body.get("id")),
                                                     expected_version=body.get("expected_version"), actor=actor,
                                                     expected_contacts=body.get("expected_contacts"))}


def _write_carryover_add(db, body, op, ctx):
    return {"carryover": carryovers.add(db, _id(body.get("visit")), body, actor=body.get("actor"))}


def _write_carryover_mark(db, body, op, ctx):
    visit_id = _id(body["visit"]) if body.get("visit") is not None else None
    return {"mark": carryovers.mark(db, _id(body.get("carryover")), visit_id, body, actor=body.get("actor"),
                                    modules=ctx.registry.bundled)}


def _write_visit_memo_add(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_memos.add(db, _id(body.get("visit")), body.get("body") or "", actor=actor,
                                         expected_memo_id=body.get("expected_memo_id"),
                                         expected_visit_version=body.get("expected_visit_version"))}


def _write_file_withdraw(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_files.withdraw(db, _id(body.get("id")), actor=actor)}


def _write_notice_ack(db, body, op, ctx):
    actor = body.get("actor")
    body["values"] = {**(body.get("values") or {}), "_registry": ctx.registry,
                      "today": visits.site_today()}
    with transaction(db):
        # The notice names its patient only inside its key, so the scope limits the notices it can match (#1206).
        record = homecare_notices.ack(db, body["values"], actor=actor,
                                      patients=links.in_scope_patient_ids(db, ctx.allowed))
    return {"record": record}


def _write_notice_unack(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_notices.unack(db, _id(body.get("id")), actor=actor)}


def _visit_post_check(db, ctx):
    def check(patient, project, message):
        params = {"patient": patient, "project": project, "message": message}
        try:
            with _sheet_post_source(db, params, ctx) as (_, channel, render, source, mid):
                return channel.get("kind") == "patient_room" and render(
                    channel, part="visit-cause", source=source, message=mid)
        except ValueError:
            # A missing post and a post in another patient's room must give the same answer.
            return False
    return check


def _write_visit_create(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        # ``write`` checks the scope of the request and of the saved record in this same transaction.
        created = visits.create(db, ctx.registry, body.get("values"), actor=actor, check_post=_visit_post_check(db, ctx))
        warnings = homecare_schedule.checked_visit_warnings(
            db, ctx.registry, body, created, position_patient_ids=links.in_scope_patient_ids(db, ctx.allowed))
        if "visit_tasks" in body:
            request = body["visit_tasks"]
            if not isinstance(request, dict) or not isinstance(request.get("module"), str):
                raise records.InvalidFields(["visit_tasks"])
            module = ctx.registry.module(request["module"])
            tasks = getattr(module.api, "visit_tasks", None)
            if tasks is None:
                raise ValueError("module_disabled")
            if created["kind"] not in visits.task_kinds(module):
                raise records.InvalidFields(["visit_tasks"])
            created["visit_tasks"] = tasks.at_creation(db, created, request.get("values"), actor=actor)
    return {"record": created, "warnings": warnings}


def _write_visit_update(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        updated = visits.update(db, ctx.registry, _id(body.get("id")), body.get("values"),
                                expected_version=body.get("expected_version"), actor=actor,
                                expected_leaves_round=body.get("expected_leaves_round"), check_post=_visit_post_check(db, ctx))
        if "contact_skip" in body:
            if updated["status"] != "done":
                raise records.InvalidFields(["contact_skip"])
            homecare_contacts.skip_tx(db, updated["visit_id"], body["contact_skip"], actor=actor)
        warnings = homecare_schedule.checked_visit_warnings(
            db, ctx.registry, body, updated, position_patient_ids=links.in_scope_patient_ids(db, ctx.allowed))
    return {"record": updated, "warnings": warnings}


def _write_output(db, body, op, ctx):
    actor = body.get("actor")
    return homecare_outputs.output(db, ctx.registry, body, actor=actor, allowed=ctx.allowed)


def _write_staff_event_create(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        created = homecare_schedule.create_tx(db, ctx.registry, body.get("values"), actor=actor)
        return {"record": created, "warnings": _visit_warnings(db, ctx, created)}


def _write_staff_event_update(db, body, op, ctx):
    actor = body.get("actor")
    event_id = _id(body.get("id"))
    with transaction(db):
        updated = homecare_schedule.update_tx(db, ctx.registry, event_id, body.get("values"),
                                              expected_version=body.get("expected_version"), actor=actor)
        return {"record": updated, "warnings": _visit_warnings(db, ctx, updated)}


def _write_staff_event_delete(db, body, op, ctx):
    actor = body.get("actor")
    return {"deleted": homecare_schedule.delete(db, _id(body.get("id")), expected_version=body.get("expected_version"),
                                                actor=actor)}


def _write_staff_create(db, body, op, ctx):
    actor = body.get("actor")
    values = body.get("values")
    if op != "patient.create" or not isinstance(values, dict) or "intake_room" not in values:
        return {"record": records.create(db, op.split(".")[0], values, actor=actor, registry=ctx.registry)}
    # Keep the room inside values so an older server rejects the unknown field instead of creating an orphan.
    values = dict(values)
    intake = values.pop("intake_room")
    if not isinstance(intake, dict) or "expected_room" not in intake:
        raise ValueError("bad_request")
    project = _id(intake.get("project"))
    with transaction(db):
        scope = {row["project_id"]: row for row in ctx.mcs_patients()}
        kind, reviewed, rooms = _check_link(db, project, scope, ctx.allowed, intake)
        _check_intake(db, project, scope, ctx.allowed, intake)
        record = records.create_tx(db, "patient", values, actor=actor, registry=ctx.registry)
        links.link_tx(db, record["patient_id"], project, actor=actor, reason=intake.get("reason", ""),
                      kind=kind, reviewed=reviewed, rooms=rooms)
        return {"record": record, "linked_project": project}


def _write_staff_update(db, body, op, ctx):
    actor = body.get("actor")
    kind = op.split(".")[0]
    return {"record": records.update(db, kind, _id(body.get("id")), body.get("values"),
                                     expected_version=body.get("expected_version"), actor=actor,
                                     registry=ctx.registry)}


def _write_identity_create(db, body, op, ctx):
    actor = body.get("actor")
    values = body.get("values") if isinstance(body.get("values"), dict) else body
    return {"record": homecare_identities.create(db, _id(values.get("staff_id")), values.get("kind"),
                                                 values.get("external_id"), actor=actor,
                                                 expected_version=body.get("expected_version"))}


def _write_identity_end(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_identities.end(db, _id(body.get("id")), actor=actor,
                                             expected_version=body.get("expected_version"))}


def _write_duty_create(db, body, op, ctx):
    actor = body.get("actor")
    values = body.get("values") if isinstance(body.get("values"), dict) else body
    return {"record": homecare_duties.create(db, _id(values.get("staff_id")), values.get("start_min"),
                                             values.get("end_min"), actor=actor,
                                             expected_version=body.get("expected_version"))}


def _write_duty_end(db, body, op, ctx):
    actor = body.get("actor")
    return {"record": homecare_duties.end(db, _id(body.get("id")), actor=actor,
                                         expected_version=body.get("expected_version"))}


def _write_session_signout(db, body, op, ctx):
    actor = body.get("actor")
    # The member signs out the session token they hold; an empty or unknown token is simply not revoked.
    token = body.get("session")
    if not isinstance(token, str) or not token:
        raise ValueError("bad_request")
    records.require_actor(db, actor)
    with transaction(db):
        revoked = homecare_sessions.revoke_session(db, token, staff_id=actor)
        if revoked:
            homecare_store.audit(db, actor, "session.signout", actor, None, {"self": True})
    return {"revoked": revoked}


def _write_session_revoke_staff(db, body, op, ctx):
    actor = body.get("actor")
    # An administrator ends every session of one member (leaving, a lost device, a login incident).
    target = _id(body.get("staff_id"))
    with transaction(db):
        records.require_actor(db, actor, admin=True)
        records.require_reviewed_staff(db, target, body.get("expected_version"))
        count = homecare_sessions.revoke_staff(db, target)
        homecare_store.audit(db, actor, "session.revoke_staff", target, None, {"revoked": count})
    return {"revoked": count}


def _write_session_revoke(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        revoked = homecare_devices.revoke_session_by_id_tx(
            db, _id(body.get("id")), actor=actor, reason=body.get("reason"))
    return {"revoked": revoked}


def _write_passkey_revoke(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return homecare_passkeys.revoke_passkey_tx(
            db, _id(body.get("id")), actor=actor, reason=body.get("reason"))


def _write_team_assign(db, body, op, ctx):
    actor = body.get("actor")
    role, seen = body.get("role"), body.get("assignments")
    if not isinstance(role, str) or not isinstance(seen, list):
        raise ValueError("bad_request")
    return {"assignment_id": team.assign(db, ctx.registry, _id(body.get("patient")), _id(body.get("staff")), role,
                                         expected_assignments=[_id(item) for item in seen], actor=actor)}


def _write_team_end(db, body, op, ctx):
    actor = body.get("actor")
    team.end(db, ctx.registry, _id(body.get("assignment")), actor=actor)
    return {"ok": True}


def _check_patient_decision(db, patient, request):
    """Validate a reviewed patient and the staff decision visible when the form was opened."""
    if "expected_patient_version" in request:
        version = request["expected_patient_version"]
        if type(version) is not int or records.get(db, "patient", patient)["version"] != version:
            raise homecare_store.Conflict("version_conflict")
    if "expected_history" in request:
        links.check_history(db, patient, request["expected_history"])


def _write_link(db, body, op, ctx):
    actor = body.get("actor")
    project = _id(body.get("project"))
    if op == "link":
        scope = {row["project_id"]: row for row in ctx.mcs_patients()}
    elif ctx.allowed is not None and project not in ctx.allowed:
        raise ValueError("project_not_allowed")
    patient = _id(body.get("patient"))
    with transaction(db):
        if op == "link":
            kind, reviewed, rooms = _check_link(db, project, scope, ctx.allowed, body)
            confirm = body.get("confirm_current", False)
            pins = {"expected_history", "expected_patient_version", "expected_room"}
            if type(confirm) is not bool or confirm and not pins.issubset(body):
                raise ValueError("bad_request")
        else:
            ids = _check_channel_scope(db, project, ctx.allowed)
            if "expected_projects" in body:
                expected = body["expected_projects"]
                if expected != ids or any(type(item) is not int for item in expected):
                    raise homecare_store.Conflict("version_conflict")
        _check_patient_decision(db, patient, body)
        if op == "link":
            links.link_tx(db, patient, project, actor=actor, reason=body.get("reason", ""), kind=kind,
                          reviewed=reviewed, confirm_current=confirm, rooms=rooms)
        else:
            links.unlink_tx(db, patient, project, actor=actor, reason=body.get("reason", ""))
    return {"ok": True}


def _write_link_bulk(db, body, op, ctx):
    actor = body.get("actor")
    rows = body.get("rows")
    reason = body.get("reason", "")
    if not isinstance(rows, list) or len(rows) > 200 or not isinstance(reason, str):
        raise ValueError("bad_request")
    records.require_actor(db, actor)
    scope = {row["project_id"]: row for row in ctx.mcs_patients()}
    index = patient_channels.chart_index(scope.values())
    results = []
    for item in rows:
        patient = project = None
        try:
            if not isinstance(item, dict):
                raise ValueError("bad_request")
            patient, project = _id(item.get("patient")), _id(item.get("project"))
            with transaction(db):
                kind, reviewed, rooms = _check_link(db, project, scope, ctx.allowed, item, index=index)
                if "expected_intake" in item:
                    if len(rows) != 1:
                        raise ValueError("bad_request")
                    _check_intake(db, project, scope, ctx.allowed, item)
                _check_patient_decision(db, patient, item)
                links.link_tx(db, patient, project, actor=actor, reason=reason, kind=kind, reviewed=reviewed, rooms=rooms)
            results.append({"patient": patient, "project": project, "ok": True})
        except homecare_store.Conflict as error:
            results.append({"patient": patient, "project": project, "ok": False, "error": str(error)})
        except (TypeError, ValueError) as error:
            code = str(error) if str(error) in ERRORS else "bad_request"
            results.append({"patient": patient, "project": project, "ok": False, "error": code})
    return {"results": results, "linked": sum(1 for row in results if row["ok"])}


def _write_notification_read(db, body, op, ctx):
    with transaction(db):
        return homecare_notifications.mark_read_tx(
            db, body.get("notification_ids"), actor=body.get("actor"), allowed_projects=ctx.allowed)


def _write_notification_mark_unread(db, body, op, ctx):
    with transaction(db):
        return homecare_notifications.mark_unread_tx(
            db, body.get("notification_ids"), actor=body.get("actor"), allowed_projects=ctx.allowed)


def _write_notification_read_all(db, body, op, ctx):
    with transaction(db):
        return homecare_notifications.mark_all_read_tx(
            db, actor=body.get("actor"), category=body.get("category") or None,
            up_to_id=body.get("up_to_id"), allowed_projects=ctx.allowed)


def _write_notification_dismiss(db, body, op, ctx):
    with transaction(db):
        return homecare_notifications.dismiss_tx(
            db, body.get("notification_id"), actor=body.get("actor"), allowed_projects=ctx.allowed)


def _write_notification_undismiss(db, body, op, ctx):
    with transaction(db):
        return homecare_notifications.undismiss_tx(
            db, body.get("notification_id"), actor=body.get("actor"), allowed_projects=ctx.allowed)


def _write_notification_snooze(db, body, op, ctx):
    with transaction(db):
        return homecare_notifications.snooze_tx(
            db, body.get("notification_id"), actor=body.get("actor"),
            until_ts=body.get("until_ts"), minutes=body.get("minutes"),
            allowed_projects=ctx.allowed)


def _write_notification_snooze_ack(db, body, op, ctx):
    with transaction(db):
        return homecare_notifications.ack_snoozes_tx(
            db, body.get("notification_ids"), actor=body.get("actor"),
            allowed_projects=ctx.allowed, generations=body.get("snooze_generations"))


def _write_bookmark_toggle(db, body, op, ctx):
    with transaction(db):
        return homecare_notifications.toggle_bookmark_tx(
            db, body.get("item_type"), body.get("item_id"),
            actor=body.get("actor"), note=body.get("note", ""),
            allowed_projects=ctx.allowed)


def _write_notification_prefs_update(db, body, op, ctx):
    with transaction(db):
        return {"prefs": homecare_notifications.update_prefs_tx(db, body.get("values"), actor=body.get("actor"))}


def _check_draft_directory(db, body):
    # Compare inside the write transaction, after request-key replay handling.
    if "draft_directory" not in body:
        return
    values = body.get("values")
    text = values.get("body", values.get("detail")) if isinstance(values, dict) else body.get("body")
    if not isinstance(text, str) or not ("@" in text or "＠" in text):
        return
    directory = [(sid, name.strip()) for sid, name in db.execute(
        "SELECT staff_id,name FROM staff WHERE active=1 ORDER BY staff_id")]
    if body["draft_directory"] != payload_hash(directory):
        # Explicit IDs are validated against active staff by the normal parser.
        # Never retarget bare names, unknown aliases or groups to a new roster.
        bare = set()
        tokens = homecare_notifications.parse_text_mention_tokens(db, text, unqualified=bare)
        if bare or any(kind != "staff" for kind, _ in tokens):
            raise records.InvalidFields(["mention_target"])


def _write_message_create(db, body, op, ctx):
    with transaction(db):
        _check_draft_directory(db, body)
        record = homecare_messages.create_tx(
            db, body.get("values"), actor=body.get("actor"), allowed_projects=ctx.allowed)
    return {"record": record}


def _write_message_update(db, body, op, ctx):
    with transaction(db):
        _check_draft_directory(db, body)
        record = homecare_messages.update_tx(
            db, body.get("message_id"), body.get("values"),
            actor=body.get("actor"), allowed_projects=ctx.allowed)
    return {"record": record}


def _write_message_react(db, body, op, ctx):
    state = {}
    if "active" in body or "version" in body:
        state = {"active": body.get("active"), "version": body.get("version")}
    with transaction(db):
        return homecare_messages.react_tx(
            db, body.get("message_id"), body.get("reaction"),
            actor=body.get("actor"), allowed_projects=ctx.allowed, **state)


def _write_message_resolve(db, body, op, ctx):
    with transaction(db):
        record = homecare_messages.resolve_tx(
            db, body.get("message_id"), body.get("resolved"),
            actor=body.get("actor"), version=body.get("version"),
            allowed_projects=ctx.allowed)
    return {"record": record}


def _write_message_ack(db, body, op, ctx):
    with transaction(db):
        record = homecare_messages.ack_tx(
            db, body.get("message_id"), actor=body.get("actor"), notification_id=body.get("notification_id"),
            note=body.get("note", ""), allowed_projects=ctx.allowed)
    return {"record": record}


def _write_message_pin(db, body, op, ctx):
    with transaction(db):
        record = homecare_messages.pin_tx(
            db, body.get("message_id"), body.get("pinned"), actor=body.get("actor"),
            version=body.get("version"), allowed_projects=ctx.allowed)
    return {"record": record}


def _write_message_archive(db, body, op, ctx):
    with transaction(db):
        record = homecare_messages.archive_tx(
            db, body.get("message_id"), actor=body.get("actor"),
            version=body.get("version"), allowed_projects=ctx.allowed)
    return {"record": record}


def _write_task_create(db, body, op, ctx):
    with transaction(db):
        _check_draft_directory(db, body)
        record = homecare_tasks.create_tx(
            db, body.get("values"), actor=body.get("actor"), allowed_projects=ctx.allowed)
    return {"record": record}


def _write_task_update(db, body, op, ctx):
    with transaction(db):
        _check_draft_directory(db, body)
        record = homecare_tasks.update_tx(
            db, body.get("task_id"), body.get("values"), notification_id=body.get("notification_id"),
            actor=body.get("actor"), allowed_projects=ctx.allowed)
    return {"record": record}


def _write_task_toggle_check(db, body, op, ctx):
    with transaction(db):
        record = homecare_tasks.toggle_check_tx(
            db, body.get("task_id"), body.get("item_id"), body.get("done"),
            actor=body.get("actor"), version=body.get("version"),
            allowed_projects=ctx.allowed)
    return {"record": record}


def _write_task_comment(db, body, op, ctx):
    with transaction(db):
        _check_draft_directory(db, body)
        record = homecare_tasks.comment_tx(
            db, body.get("task_id"), body.get("body"),
            actor=body.get("actor"), allowed_projects=ctx.allowed)
    return {"record": record}


def _write_task_bulk_update(db, body, op, ctx):
    with transaction(db):
        result = homecare_tasks.bulk_update_tx(
            db, body.get("items"), body.get("values"),
            actor=body.get("actor"), allowed_projects=ctx.allowed)
    return result


WRITES = {
    "meeting.create": homecare_registry.write(_write_meeting_create, level="nonclinical_write"),
    "online-meeting.record": homecare_registry.write(_write_online_meeting_record, level="nonclinical_write"),
    "notice.generate": homecare_registry.write(_write_notice_generate, level="nonclinical_write", idempotent=True),
    "notice-draft.edit": homecare_registry.write(_write_notice_draft_edit, level="nonclinical_write"),
    "notice-draft.approve": homecare_registry.write(_write_notice_draft_approve, level="nonclinical_write", idempotent=True),
    "notice-draft.cancel": homecare_registry.write(_write_notice_draft_cancel, level="nonclinical_write"),
    "reply.create": homecare_registry.write(_write_reply_create, level="nonclinical_write"),
    "reply.edit": homecare_registry.write(_write_reply_edit, level="nonclinical_write"),
    "reply.approve": homecare_registry.write(_write_reply_approve, level="nonclinical_write", idempotent=True),
    "reply.cancel": homecare_registry.write(_write_reply_cancel, level="nonclinical_write"),
    "online-meeting.cancel": homecare_registry.write(_write_online_meeting_cancel, level="nonclinical_write"),
    "meeting.update": homecare_registry.write(_write_meeting_update, level="nonclinical_write", row_refs=_MEETING),
    "meeting.transfer-discharge": homecare_registry.write(_write_meeting_transfer_discharge, level="nonclinical_write",
        row_refs=_MEETING),
    "meeting.transfer-first-visit": homecare_registry.write(_write_meeting_transfer_first_visit, level="nonclinical_write",
        row_refs=_MEETING),
    "meeting.answer-document": homecare_registry.write(
        _write_meeting_answer_document, level="nonclinical_write", effect="output",
        row_refs=_MEETING),
    # The posts are read before the write transaction, which checks the scope and the ledger again.
    "visit-suggestions.generate": homecare_registry.write(_write_visit_suggestions_generate, transactional=False,
                                                          level="nonclinical_write"),
    "suggestion.accept": homecare_registry.write(_write_suggestion_accept, level="nonclinical_write", row_refs=_SUGGESTION),
    "suggestion.reject": homecare_registry.write(_write_suggestion_reject, level="nonclinical_write", row_refs=_SUGGESTION),
    "suggestion.propose": homecare_registry.write(_write_suggestion_propose, idempotent=True, level="nonclinical_write"),
    "visit-proposal.confirm": homecare_registry.write(_write_visit_proposal_confirm, level="nonclinical_write"),
    "visit-proposal.preview": homecare_registry.write(_preview_visit_proposal, level="nonclinical_write"),
    "external-visit.create": homecare_registry.write(_write_external_visit_create, level="nonclinical_write"),
    "external-visit.update": homecare_registry.write(_write_external_visit_update, level="nonclinical_write",
        row_refs=(("id", "external_visits", "external_id", False),)),
    "patient-preferences.update": homecare_registry.write(_write_patient_preferences_update, level="nonclinical_write"),
    "organization.create": homecare_registry.write(_write_organization_create, level="nonclinical_write"),
    "organization.update": homecare_registry.write(_write_organization_update, level="nonclinical_write"),
    "organization-contact.create": homecare_registry.write(_write_organization_contact_create, level="nonclinical_write"),
    "organization-contact.update": homecare_registry.write(_write_organization_contact_update, level="nonclinical_write"),
    "patient-organization.link": homecare_registry.write(_write_patient_organization_link, level="nonclinical_write"),
    "patient-organization.end": homecare_registry.write(_write_patient_organization_end, level="nonclinical_write",
        row_refs=(("id", "patient_organizations", "link_id", False),)),
    "patient-professional.review": homecare_registry.write(_write_patient_professional, level="nonclinical_write"),
    "patient-professional.link": homecare_registry.write(_write_patient_professional, level="nonclinical_write"),
    "patient-professional.end": homecare_registry.write(_write_patient_professional, level="nonclinical_write"),
    "monthly-review.mark": homecare_registry.write(_write_monthly_review_mark, level="nonclinical_write"),
    "handover.record": homecare_registry.write(_write_handover_record, level="nonclinical_write"),
    "handover.reverse": homecare_registry.write(_write_handover_reverse, level="nonclinical_write"),
    "recipient-schedule.issue": homecare_registry.write(_write_recipient_schedule_issue, level="nonclinical_write", effect="output"),
    "check.dismiss": homecare_registry.write(_write_check_decision, level="nonclinical_write"),
    "check.restore": homecare_registry.write(_write_check_decision, level="nonclinical_write"),
    "statistics.favorite": homecare_registry.write(_write_statistics_favorite, idempotent=True, level="nonclinical_write"),
    "availability.update": homecare_registry.write(_write_availability_update, level="nonclinical_write"),
    "duty-assignment.create": homecare_registry.write(_write_duty_assignment_create, level="nonclinical_write"),
    "duty-assignment.update": homecare_registry.write(_write_duty_assignment_update, level="nonclinical_write"),
    "duty-assignment.end": homecare_registry.write(_write_duty_assignment_end, level="nonclinical_write"),
    "duty-kind.create": homecare_registry.write(_write_duty_kind_create, level="nonclinical_write"),
    "external-intake.record": homecare_registry.write(_write_external_intake_record, level="nonclinical_write"),
    "external-id.confirm": homecare_registry.write(_write_external_id_confirm, level="nonclinical_write"),
    "external-id.unlink": homecare_registry.write(_write_external_id_unlink, level="nonclinical_write"),
    "external-intake.dismiss": homecare_registry.write(_write_external_intake_dismiss, level="nonclinical_write"),
    "shift.set": homecare_registry.write(_write_shift_set, level="nonclinical_write"),
    "shift.clear": homecare_registry.write(_write_shift_clear, level="nonclinical_write"),
    "shift-kind.create": homecare_registry.write(_write_shift_kind_create, level="nonclinical_write"),
    "shift-kind.update": homecare_registry.write(_write_shift_kind_update, level="nonclinical_write"),
    "shift-kind.end": homecare_registry.write(_write_shift_kind_end, level="nonclinical_write"),
    "shift-kind.seed": homecare_registry.write(_write_shift_kind_seed, level="nonclinical_write"),
    "duty-kind.update": homecare_registry.write(_write_duty_kind_update, level="nonclinical_write"),
    "duty-kind.end": homecare_registry.write(_write_duty_kind_end, level="nonclinical_write"),
    "duty-swap.request": homecare_registry.write(_write_duty_swap_request, level="nonclinical_write"),
    "duty-swap.decide": homecare_registry.write(_write_duty_swap_decide, level="nonclinical_write"),
    "series.create": homecare_registry.write(_write_series_create, level="nonclinical_write"),
    "series.update": homecare_registry.write(_write_series_update, level="nonclinical_write", row_refs=_SERIES),
    "series.stop": homecare_registry.write(_write_series_stop, level="nonclinical_write", row_refs=_SERIES),
    "series.generate": homecare_registry.write(_write_series_generate, level="nonclinical_write", row_refs=_SERIES),
    "settings.update": homecare_registry.write(_write_settings_update, transactional=False, level="nonclinical_write"),
    "inference.start": homecare_registry.write(inference_runs.change, transactional=False, level="clinical_draft"),
    "inference.cancel": homecare_registry.write(inference_runs.change, transactional=False, level="clinical_draft"),
    "map.download": homecare_registry.write(_write_map_update, transactional=False, level="nonclinical_write"),
    "map.cancel": homecare_registry.write(_write_map_update, level="nonclinical_write"),
    "map.restore": homecare_registry.write(_write_map_update, transactional=False, level="nonclinical_write"),
    "route.background": homecare_registry.write(homecare_visit_map.background, transactional=False, level="nonclinical_write"),
    # Heavy local route calculations run outside the write transaction. Check their inputs again before saving.
    "route.plan": homecare_registry.write(_write_route_plan, transactional=False, level="nonclinical_write"),
    "route.candidates": homecare_registry.write(homecare_route_candidates.handle, transactional=False, level="nonclinical_write"),
    "route.trial": homecare_registry.write(homecare_trial.handle, transactional=False, level="nonclinical_write"),
    "route.suggest": homecare_registry.write(homecare_route_suggestions.handle, transactional=False, level="nonclinical_write"),
    "route.apply": homecare_registry.write(homecare_route_suggestions.handle, transactional=False, level="nonclinical_write"),
    "route.map": homecare_registry.write(homecare_visit_map.handle, transactional=False, level="nonclinical_write"),
    "route.location": homecare_registry.write(homecare_visit_map.handle, level="nonclinical_write"),
    "route.location.save": homecare_registry.write(homecare_visit_map.handle, level="nonclinical_write"),
    "facility.create": homecare_registry.write(_write_facility_create, level="nonclinical_write"),
    "facility.update": homecare_registry.write(_write_facility_update, level="nonclinical_write"),
    "facility.import": homecare_registry.write(_write_facility_import, level="nonclinical_write"),
    "facility-unit.create": homecare_registry.write(_write_facility_unit_create, level="nonclinical_write"),
    "unit.update": homecare_registry.write(_write_unit_update, level="nonclinical_write"),
    "facility-contact.create": homecare_registry.write(_write_facility_contact_create, level="nonclinical_write"),
    "facility-contact.update": homecare_registry.write(_write_facility_contact_update, level="nonclinical_write"),
    "referral.create": homecare_registry.write(_write_referral_create, level="nonclinical_write"),
    "site.create": homecare_registry.write(_write_site_create, level="nonclinical_write"),
    "site.retire": homecare_registry.write(_write_site_retire, level="nonclinical_write"),
    "site.assign-staff": homecare_registry.write(_write_site_assign_staff, level="nonclinical_write"),
    "site.unassign-staff": homecare_registry.write(_write_site_unassign_staff, level="nonclinical_write"),
    "site.assign-patient": homecare_registry.write(_write_site_assign_patient, level="nonclinical_write"),
    "absence-proposal.propose": homecare_registry.write(_write_absence_proposal_propose, level="clinical_draft"),
    "absence-proposal.postpone": homecare_registry.write(_write_absence_proposal_postpone, level="clinical_draft"),
    "absence-proposal.withdraw": homecare_registry.write(_write_absence_proposal_withdraw, level="clinical_draft"),
    "absence-proposal.adopt": homecare_registry.write(_write_absence_proposal_adopt, level="clinical_confirm"),
    "round-outcome.record": homecare_registry.write(_write_round_outcome_record, level="clinical_confirm"),
    "sheet.issue": homecare_registry.write(_write_sheet_issue, level="clinical_draft"),
    "sheet-line.confirm": homecare_registry.write(_write_sheet_line_confirm, level="clinical_confirm"),
    "partner-visit.record": homecare_registry.write(_write_partner_visit_record, level="nonclinical_write"),
    "partner-visit.reverse": homecare_registry.write(_write_partner_visit_reverse, level="nonclinical_write"),
    "meeting-inquiry.ask": homecare_registry.write(_write_meeting_inquiry_ask, level="nonclinical_write"),
    "meeting-inquiry.revise": homecare_registry.write(_write_meeting_inquiry_revise, level="nonclinical_write"),
    "meeting-inquiry.answer": homecare_registry.write(_write_meeting_inquiry_answer, level="nonclinical_write"),
    "disaster.create": homecare_registry.write(_write_disaster_create, level="nonclinical_write"),
    "disaster.end": homecare_registry.write(_write_disaster_end, level="nonclinical_write"),
    "disaster.record": homecare_registry.write(_write_disaster_record, level="nonclinical_write"),
    "referral.update": homecare_registry.write(_write_referral_update, level="nonclinical_write"),
    "referral.transition": homecare_registry.write(_write_referral_transition, level="nonclinical_write"),
    "round.create": homecare_registry.write(_write_round_create, level="nonclinical_write"),
    "round.update": homecare_registry.write(_write_round_update, level="nonclinical_write", row_refs=_ROUND),
    "round.add": homecare_registry.write(_write_round_add, level="nonclinical_write", row_refs=_ROUND),
    "round.complete": homecare_registry.write(_write_round_complete, level="nonclinical_write", row_refs=_ROUND),
    "round.cancel": homecare_registry.write(_write_round_complete, level="nonclinical_write", row_refs=_ROUND),
    "absence.start": homecare_registry.write(_write_absence_start, level="nonclinical_write"),
    "absence.update": homecare_registry.write(_write_absence_update, level="nonclinical_write", row_refs=_ABSENCE),
    "absence.end": homecare_registry.write(_write_absence_end, level="nonclinical_write", row_refs=_ABSENCE),
    "absence.cancel-visits": homecare_registry.write(_write_absence_cancel_visits, level="nonclinical_write",
        row_refs=_ABSENCE),
    "visit-batch.revert": homecare_registry.write(_write_visit_batch_revert, level="nonclinical_write",
        row_refs=(("id", "visit_batch_items JOIN visits USING(visit_id)", "visit_batch_items.batch_id", False),)),
    "residency.start": homecare_registry.write(_write_residency_start, level="nonclinical_write"),
    "residency.update": homecare_registry.write(_write_residency_update, level="nonclinical_write", row_refs=_RESIDENCY),
    "residency.end": homecare_registry.write(_write_residency_end, level="nonclinical_write", row_refs=_RESIDENCY),
    "followup.mark": homecare_registry.write(_write_followup_mark, level="nonclinical_write"),
    "condition.create": homecare_registry.write(_write_condition_create, level="nonclinical_write"),
    "condition.update": homecare_registry.write(_write_condition_update, level="nonclinical_write", row_refs=_CONDITION),
    "condition.end": homecare_registry.write(_write_condition_end, level="nonclinical_write", row_refs=_CONDITION),
    "condition.set-primary": homecare_registry.write(_write_condition_set_primary, level="nonclinical_write",
        row_refs=_CONDITION),
    "allergy.create": homecare_registry.write(_write_allergy_create, level="nonclinical_write"),
    "allergy.update": homecare_registry.write(_write_allergy_update, level="nonclinical_write", row_refs=_ALLERGY),
    "allergy.end": homecare_registry.write(_write_allergy_end, level="nonclinical_write", row_refs=_ALLERGY),
    "allergy.none": homecare_registry.write(_write_allergy_none, level="nonclinical_write"),
    "keyperson.create": homecare_registry.write(_write_keyperson_create, level="nonclinical_write"),
    "keyperson.update": homecare_registry.write(_write_keyperson_update, level="nonclinical_write", row_refs=_KEYPERSON),
    "keyperson.reorder": homecare_registry.write(_write_keyperson_reorder, level="nonclinical_write"),
    "keyperson.deactivate": homecare_registry.write(_write_keyperson_deactivate, level="nonclinical_write",
        row_refs=_KEYPERSON),
    "visit_carryover.add": homecare_registry.write(_write_carryover_add, level="nonclinical_write",
        row_refs=(("visit", "visits", "visit_id", False),)),
    "visit_carryover.mark": homecare_registry.write(_write_carryover_mark, level="nonclinical_write",
        row_refs=(("carryover", "visit_carryovers", "carryover_id", False),
                  ("visit", "visits", "visit_id", False))),
    "visit_memo.add": homecare_registry.write(_write_visit_memo_add, level="nonclinical_write",
        row_refs=(("visit", "visits", "visit_id", False),)),
    "file.withdraw": homecare_registry.write(_write_file_withdraw, level="nonclinical_write",
        row_refs=(("id", "patient_files", "file_id", False),)),
    "document.save": homecare_registry.write(document_routes.write_save, level="clinical_draft", row_refs=_DOCUMENT),
    # Runs the module's drafter between two short transactions of its own.
    "document.suggest": homecare_registry.write(document_routes.write_suggest, transactional=False, level="clinical_draft",
        row_refs=_DOCUMENT),
    "document.generate": homecare_registry.write(document_routes.write_generate, transactional=False, level="clinical_draft",
        row_refs=_DOCUMENT),
    "document.discard": homecare_registry.write(document_routes.write_discard, level="clinical_draft", row_refs=_DOCUMENT),
    # Every kind confirms with a sign-in, also one that declares neither a qualification nor a role.
    "document.confirm": homecare_registry.write(document_routes.write_confirm, level="clinical_confirm", row_refs=_DOCUMENT),
    "document.correct": homecare_registry.write(document_routes.write_correct, level="clinical_confirm", row_refs=_DOCUMENT),
    "document.correct-cancel": homecare_registry.write(document_routes.write_correct_cancel, level="clinical_confirm",
        row_refs=_DOCUMENT),
    "document.output": homecare_registry.write(document_routes.write_output, level="nonclinical_write", effect="output",
        row_refs=_DOCUMENT),
    "document.output-bundle": homecare_registry.write(document_routes.write_output_bundle, level="nonclinical_write", effect="output"),
    "document.provided": homecare_registry.write(document_routes.write_provided, level="nonclinical_write",
        row_refs=_DOCUMENT),
    "document.provision-reverse": homecare_registry.write(document_routes.write_provision_reverse, level="nonclinical_write",
        row_refs=(("id", "document_provisions JOIN documents USING(document_id)", "document_provisions.provision_id", False),)),
    # 同意を外す記録は同じ要求の中で音声を消すので、消すのは取引を閉じた後（範囲は呼ぶ前と取引の中で確かめる）。
    "audio-consent.record": homecare_registry.write(audio_routes.write_consent_record, transactional=False,
                                                    level="nonclinical_write"),
    "audio-consent.revoke": homecare_registry.write(audio_routes.write_consent_revoke, transactional=False,
                                                    level="nonclinical_write"),
    "audio-diarization-consent.record": homecare_registry.write(audio_routes.write_diarization_consent_record,
                                                                transactional=False, level="nonclinical_write"),
    "audio-diarization-consent.revoke": homecare_registry.write(audio_routes.write_diarization_consent_revoke,
                                                                transactional=False, level="nonclinical_write"),
    # 録り始めと片の受取りは臨床の材料を作るので下書きの段階。止める・断るはいつでもできる。
    # 足せない片は区間を「欠けあり」で閉じてから断るので、片は外側の取引で包まない（包むと閉じたことも巻き戻る）。
    "audio.start": homecare_registry.write(audio_routes.write_start, level="clinical_draft", row_refs=_AUDIO_TARGET),
    "audio.piece": homecare_registry.write(audio_routes.write_piece, transactional=False, level="clinical_draft",
        row_refs=_AUDIO_TARGET),
    "audio.stop": homecare_registry.write(audio_routes.write_stop, level="nonclinical_write", row_refs=_AUDIO_TARGET),
    "audio.refuse": homecare_registry.write(audio_routes.write_refuse, transactional=False, level="nonclinical_write",
        row_refs=_AUDIO_TARGET),
    "audio.mark.add": homecare_registry.write(audio_routes.write_mark_add, transactional=False,
        level="nonclinical_write", row_refs=_AUDIO_VISIT),
    "notice.ack": homecare_registry.write(_write_notice_ack, level="nonclinical_write"),
    "notice.unack": homecare_registry.write(_write_notice_unack, level="nonclinical_write",
        row_refs=(("id", "notice_acks", "ack_id", False),)),
    "visit.create": homecare_registry.write(_write_visit_create, level="nonclinical_write"),
    "visit.update": homecare_registry.write(_write_visit_update, level="nonclinical_write",
        row_refs=(("id", "visits", "visit_id", False),)),
    "output": homecare_registry.write(_write_output, level="nonclinical_write", effect="output"),
    "staff-event.create": homecare_registry.write(_write_staff_event_create, level="nonclinical_write"),
    "staff-event.update": homecare_registry.write(_write_staff_event_update, level="nonclinical_write"),
    "staff-event.delete": homecare_registry.write(_write_staff_event_delete, level="nonclinical_write"),
    "staff.create": homecare_registry.write(_write_staff_create, actor="first_optional", level="nonclinical_write"),
    "patient.create": homecare_registry.write(_write_staff_create, level="nonclinical_write"),
    "staff.update": homecare_registry.write(_write_staff_update, level="nonclinical_write"),
    "patient.update": homecare_registry.write(_write_staff_update, level="nonclinical_write",
        row_refs=(("id", "patients", "patient_id", False),)),
    "identity.create": homecare_registry.write(_write_identity_create, level="nonclinical_write"),
    "identity.end": homecare_registry.write(_write_identity_end, level="nonclinical_write"),
    "duty.create": homecare_registry.write(_write_duty_create, level="nonclinical_write"),
    "duty.end": homecare_registry.write(_write_duty_end, level="nonclinical_write"),
    "session.signout": homecare_registry.write(_write_session_signout, level="nonclinical_write"),
    "session.revoke_staff": homecare_registry.write(_write_session_revoke_staff, level="nonclinical_write"),
    "session.revoke": homecare_registry.write(_write_session_revoke, level="nonclinical_write"),
    "passkey.revoke": homecare_registry.write(_write_passkey_revoke, level="nonclinical_write"),
    "team.assign": homecare_registry.write(_write_team_assign, level="nonclinical_write"),
    "team.end": homecare_registry.write(_write_team_end, level="nonclinical_write",
        row_refs=(("assignment", "care_team", "assignment_id", False),)),
    "link": homecare_registry.write(_write_link, level="nonclinical_write"),
    "unlink": homecare_registry.write(_write_link, level="nonclinical_write"),
    "link.bulk": homecare_registry.write(_write_link_bulk, transactional=False, level="nonclinical_write"),
    "notification.read": homecare_registry.write(_write_notification_read, level="nonclinical_write"),
    "notification.mark-unread": homecare_registry.write(_write_notification_mark_unread, level="nonclinical_write"),
    "notification.read-all": homecare_registry.write(_write_notification_read_all, level="nonclinical_write"),
    "notification.dismiss": homecare_registry.write(_write_notification_dismiss, level="nonclinical_write"),
    "notification.undismiss": homecare_registry.write(_write_notification_undismiss, level="nonclinical_write"),
    "notification.snooze": homecare_registry.write(_write_notification_snooze, level="nonclinical_write"),
    "notification.snooze-ack": homecare_registry.write(_write_notification_snooze_ack, level="nonclinical_write"),
    "bookmark.toggle": homecare_registry.write(_write_bookmark_toggle, level="nonclinical_write"),
    "notification-prefs.update": homecare_registry.write(_write_notification_prefs_update, level="nonclinical_write"),
    "message.create": homecare_registry.write(_write_message_create, level="nonclinical_write"),
    "message.update": homecare_registry.write(_write_message_update, level="nonclinical_write"),
    "message.react": homecare_registry.write(_write_message_react, level="nonclinical_write"),
    "message.resolve": homecare_registry.write(_write_message_resolve, level="nonclinical_write"),
    "message.ack": homecare_registry.write(_write_message_ack, level="nonclinical_write"),
    "message.pin": homecare_registry.write(_write_message_pin, level="nonclinical_write"),
    "message.archive": homecare_registry.write(_write_message_archive, level="nonclinical_write"),
    "task.create": homecare_registry.write(_write_task_create, level="nonclinical_write"),
    "task.update": homecare_registry.write(_write_task_update, level="nonclinical_write"),
    "task.toggle-check": homecare_registry.write(_write_task_toggle_check, level="nonclinical_write"),
    "task.comment": homecare_registry.write(_write_task_comment, level="nonclinical_write"),
    "task.bulk-update": homecare_registry.write(_write_task_bulk_update, level="nonclinical_write"),
}

# 機能別の経路モジュール（homecare_routes_extensions.MODULES）の経路・範囲の分類・符号を足す。
READS, WRITES, _WRITE_ROW_REFS, _DIRECT_OR_NO_PATIENT_WRITES, ERRORS = homecare_routes_extensions.merged(
    READS, WRITES, homecare_registry.row_references(WRITES), _DIRECT_OR_NO_PATIENT_WRITES, ERRORS)


def sheet(db, patient_id, *, registry, mcs_patients=_empty_list, today=None, allowed=None, part=None):
    """What to have in hand on a visit: the record, care team, recent and next visits, each module's part and
    the linked MCS room when it is inside the launch scope."""
    if part == "chat":
        patient = db.execute("SELECT patient_id, name, caution_note, version FROM patients WHERE patient_id=?",
                             (patient_id,)).fetchone()
        if patient is None:
            raise ValueError("not_found")
        patient = dict(patient)
    else:
        patient = records.get(db, "patient", patient_id)
    if not links.patient_in_scope(db, patient_id, allowed):
        return {"patient": {"patient_id": patient_id}, "clinical_restricted": True,
                "mcs": homecare_sheet.sheet_channel(db, patient_id, mcs_patients(), [], allowed)}
    today = today or visits.site_today()
    result = {"patient": {"patient_id": patient_id, "version": patient["version"]}}
    if part in ("overview", "details"):
        result["sheet_revision"] = f"{homecare_scope.ledger_version(db)}:{today}"
    if part != "details":
        if part != "chat":
            patient["current_residency"] = homecare_facilities.residencies_on(db, [patient_id], today).get(patient_id)
            stay = patient["current_residency"]
            if stay and _facility_in_scope(db, stay["facility_id"], allowed, today=today):
                window = homecare_facilities.shared_window(db, stay["facility_id"])
                if window:
                    stay["shared_window"] = window
            patient["keypersons"] = homecare_keypersons.for_patient(db, patient_id)
            patient["first_visit_on"] = visits.first_done_date(db, patient_id)
            patient["tags"] = homecare_tags.for_patients(db, [patient_id], "visit_sheet").get(patient_id, [])
        result["patient"] = {
            **patient,
            "conditions": homecare_conditions.for_patient(db, patient_id),
            "allergies": homecare_conditions.allergies_for_patient(db, patient_id),
        }
        result["profile_sections"] = homecare_profiles.on_sheet(db, patient_id, alerts_only=part == "chat", registry=registry)
    if part in ("overview", "chat"):
        # Keep the verified room for view auditing without reading visit history.
        result["mcs"] = homecare_sheet.sheet_channel(db, patient_id, mcs_patients(), [], allowed)
        return result
    recent = visits.done(db, patient_id)
    rooms = tuple(mcs_patients())
    return {**result, "team": team.current(db, patient_id),
            "professionals": homecare_professionals.active(db, patient_id, allowed=allowed, mcs_patients=lambda: rooms),
            "files": homecare_files.of_patient(db, patient_id),
            "file_rules": homecare_files.rules(),
            "next_visits": homecare_contacts.attach_visit_contacts(db, visits.upcoming(db, patient_id, today)),
            "recent_visits": recent,
            "modules": {module.name: module.api.sheet(db, patient_id)
                        for module in registry.modules if getattr(module.api, "sheet", None) is not None},
            "mcs": homecare_sheet.sheet_channel(db, patient_id, rooms, recent, allowed)}


def error_body(exc):
    """The browser-safe error for an exception a route raised.

    A document refusal answers its code alone: the detail can carry what the request sent.
    ``request_key_unused`` says the create itself refused and stored nothing under its request key."""
    if isinstance(exc, records.InvalidFields):
        body = {"error": "invalid_fields", "fields": exc.fields}
    else:
        code = exc.code if isinstance(exc, ContractError) else str(exc)
        known = code in ERRORS or getattr(exc, "module_error", False) is True
        body = {"error": code if known else "bad_request"}
        if known and getattr(exc, "fields", None):
            body["fields"] = exc.fields
    if getattr(exc, "batch_index", None) is not None:
        body["batch_index"] = exc.batch_index
    if getattr(exc, "request_key_unused", False):
        body["request_key_unused"] = True
    return body
