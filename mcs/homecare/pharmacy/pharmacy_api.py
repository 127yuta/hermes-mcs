"""The pharmacy module's routes under api/hc/pharmacy/, reached through the core's dispatcher."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext

import homecare_contacts
import homecare_scope
import homecare_registry
import homecare_write_requests
from homecare_records import InvalidFields, calendar_date, get as records_get, page, record_id as _id, require_actor, unknown_fields
from homecare_store import Conflict, in_values, read_snapshot, transaction
from mcs_util import positive
import pharmacy_conversation
import pharmacy_transcript_candidates
import pharmacy_transcript_clinical
import pharmacy_transcript_followup
import pharmacy_transcript_sources as transcript_sources
import pharmacy_dispensing_api as dispensing_api
import pharmacy_fill_basis as fill_basis
import pharmacy_paper_lifecycle as paper_lifecycle
import pharmacy_adopted as adopted
import pharmacy_directions as directions
import pharmacy_drug_search as drug_search
import pharmacy_rx_products as rx_products
import pharmacy_instructions
import pharmacy_prescriptions as prescriptions
import pharmacy_rp_split_review as split_review
import pharmacy_read_mappings as read_mappings
import pharmacy_read_session as read_session
import pharmacy_evidence_resume as evidence_resume
import pharmacy_read_matches as read_matches
import pharmacy_registration as registration
import pharmacy_source_comparison_loader
import pharmacy_sources as sources
import pharmacy_checklist
import pharmacy_staff
import pharmacy_entry_stats
import pharmacy_entry_preview as entry_preview
import pharmacy_prep
import pharmacy_supply
import pharmacy_supply_observations as supply_observations
import pharmacy_receipts as receipts
import pharmacy_residuals as residuals
import pharmacy_residual_evidence
import pharmacy_registration_evidence as registration_evidence
from pharmacy_registration_evidence import recovery_features as recovery_features
import pharmacy_carryover_registration as carryover_registration
import pharmacy_inquiries as inquiries
from pharmacy_contact_topics import inquiries_for_contacts as inquiries_for_contacts
import pharmacy_change_impact
import pharmacy_change_reasons
import pharmacy_medication_changes as medication
import pharmacy_medication_review
import pharmacy_change_worklist
import pharmacy_hearings
import pharmacy_goals
import pharmacy_hearing_organize
import pharmacy_home_observations
import pharmacy_life
import pharmacy_life_timeline
import pharmacy_onsite_checks
from pharmacy_onsite_sources import carryover_scopes as carryover_scopes
import pharmacy_problem_candidates
import pharmacy_reuse
import pharmacy_rounds
import pharmacy_state_review
import pharmacy_statistics
import pharmacy_wishes
import pharmacy_discharge
import pharmacy_care_transitions
import pharmacy_symptoms
import pharmacy_matching
import pharmacy_brief_digest
import pharmacy_outcomes
import pharmacy_problems as problems
import pharmacy_deliveries
import pharmacy_handover
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_handoff_read as handoff_read
import pharmacy_dispensing_order_review as order_review
import pharmacy_usage_master as usage_master
import pharmacy_usage_presets as usage_presets
import pharmacy_copy as copying
import pharmacy_change_causes as change_causes
import pharmacy_drug_links as drug_links
import pharmacy_drug_timeline as drug_timeline
import pharmacy_counting as counting
import pharmacy_coverages as coverages
import pharmacy_count_exceptions as count_exceptions
import pharmacy_cooperation as cooperation
import pharmacy_cooperation_templates as templates
import pharmacy_episodes as episodes
import pharmacy_visit_run as visit_run

# Route handlers' dependencies, hoisted to module level; pharmacy_module stays function-local (circular).
import homecare_external_visits as external
import homecare_links
import homecare_schedule
import homecare_visits as visits
import pharmacy_care_plans as care_plans
import pharmacy_care_reviews as care_reviews
import pharmacy_chart_copy as chart_copy
import pharmacy_report_copy
import pharmacy_expected
import pharmacy_facility_sheet
import pharmacy_holiday_prep
import pharmacy_plan_document as plan_document
import pharmacy_previsit as previsit
import pharmacy_visit_choices
import pharmacy_dose_timing
import pharmacy_duration_stats
import pharmacy_visit_windows
import pharmacy_post_candidates
import pharmacy_facility_rx_calendar
import pharmacy_memo_draft
import pharmacy_notices
import pharmacy_outlook
import pharmacy_report_shorten
import pharmacy_records_reports as records_reports
import pharmacy_requirements as requirements
import pharmacy_visit_marks
import pharmacy_report_status
import pharmacy_visit_candidates
import pharmacy_visit_report as visit_report
import pharmacy_visit_report_set as visit_report_set
import pharmacy_report_review
import pharmacy_visit_tasks as visit_tasks


# One mapping for every inference purpose of this module: a second assignment would drop the earlier ones.
INFERENCES = {purpose.CODE: purpose.PURPOSE for purpose in (pharmacy_memo_draft, pharmacy_conversation,
                                                          pharmacy_report_shorten, pharmacy_brief_digest,
                                                          pharmacy_hearing_organize, pharmacy_transcript_candidates)}


def brief_supplement(db, ctx, patient, channel, data, *, scope="all", digest=None):
    """Only the authorized snapshot may contribute data to the current patient's brief."""
    if scope == "all":
        pharmacy_brief_digest.supplement(db, ctx, patient, channel, data, defer=digest == "fixed")
    if digest != "only":
        pharmacy_state_review.supplement(db, ctx, patient, channel, data)


def _optional_id(value):
    return None if value in (None, "") else _id(value)


def _months(value):
    if value in (None, ""):
        return 3
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if type(value) is not int or not 1 <= value <= 12:
        raise ValueError("bad_request")
    return value


def _maybe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def offboarding_work_items(db, staff_id):
    """The pharmacy part of the administrator's pre-deactivation review."""
    return episodes.offboarding_work_items(db, staff_id)


def visit_progress(db, visit_ids):
    """Where the visits stand on their way, for the day list and the route calculation."""
    return episodes.visit_progress(db, visit_ids)


def building_count_kinds():
    """単一建物の人数に数える訪問の種類（#577）。配薬のみと用件だけの訪問は数えない。"""
    return ("pharmacy.home_visit", "pharmacy.emergency_visit", "pharmacy.physician_joint",
            "pharmacy.emergency_joint", "pharmacy.multi_staff", "pharmacy.transition_initial",
            "pharmacy.online", "pharmacy.leftover_check")


def visit_unsaved(db, visit_ids):
    """The pharmacy's unsaved-record evidence for the round's return list (#1954)."""
    return episodes.visit_unsaved(db, visit_ids)


def schedule_progress(db, items, *, ctx=None):
    """Reuse the day board's progress read to attach preparation to its visible appointments."""
    return visit_tasks.attach_preparation(db, items, ctx=ctx)


def facility_sheet(db, patient_ids, day):
    """The prescription changes of a facility's residents, for the core's one sheet per facility."""
    return pharmacy_facility_sheet.items(db, patient_ids, day)


def schedule_checks(db, registry, start, end):
    """The module's schedule-check findings for one period, merged into the core's schedule-checks read."""
    import pharmacy_checks
    return pharmacy_checks.run(db, registry, start, end)


def notices(db, today):
    """The enabled pharmacy rules' ledger notices (#627)."""
    return pharmacy_notices.rows(db, today)


def notice_tallies(db, today):
    """The patients the enabled forecast rules leave out of the notices, by reason."""
    return pharmacy_notices.tallies(db, today)


def outlook(db, patient_ids, today):
    """The pharmacy's dates beside each patient's next visit on the patient list (#625)."""
    return pharmacy_outlook.rows(db, patient_ids, today)


def calendar_marks(db, patient_id, start, end):
    """The prescription days and the forecasts of one patient's month calendar (#628)."""
    return pharmacy_outlook.calendar(db, patient_id, start, end, visits.site_today())


def notice_rules_off(db):
    """The rules the settings switch off: a notice of theirs that is missing says nothing about the ledger."""
    return pharmacy_notices.switched_off(db)


def route_rules():
    """Keep the occupation's team role, visit codes and prescription evidence in this module."""
    from pharmacy_module import TASKS
    return {"role": "pharmacy.primary_pharmacist", "regular": "pharmacy.home_visit",
            "urgent": "pharmacy.emergency_visit", "needs": pharmacy_visit_candidates.route_needs,
            "activities": ("pharmacy.physician_joint", *TASKS, "pharmacy.delivery"),
            "joint": "pharmacy.physician_joint"}


def run_importer(code, ledger_db, homecare_db, registry, *, limit):
    """Run one of the module's declared importers (#1019): the cooperative-pharmacy template posts from the MCS ledger."""
    if code != "pharmacy.cooperation_import":
        raise ValueError("unknown_importer")
    import pharmacy_cooperation_import
    return pharmacy_cooperation_import.scan_messages(ledger_db, homecare_db, registry, limit=limit)



def restrict_search(db, source, rows):
    """Keep restrictions on shared records even when pharmacy is disabled."""
    import pharmacy_search
    if source == "visits":
        return pharmacy_search.visit_memos(db, rows)
    if source == "profiles":
        return pharmacy_search.searchable_values(db, rows, "patient_id", ("profile",))
    return rows


def search_providers(search):
    """Offer pharmacy records only through the registry of enabled modules."""
    import pharmacy_search
    return pharmacy_search.providers(search)


def read(db, route, params, *, registry=None, mcs_patients=None, allowed=None, actor_context=None,
         care_events=None):
    """GET api/hc/pharmacy/<route>; one registry entry per route (#933).

    ``allowed`` is the launch's set of visible MCS rooms (None for the whole office), as in the core's reads."""
    return homecare_scope.read_module(ROUTES, db, route, params, registry=registry, mcs_patients=mcs_patients,
                                      allowed=allowed, actor_context=actor_context, care_events=care_events)


# ---- read route handlers: one function per route, gathered in READS below (#933) ----

def _write_post_candidate_record(db, body, op, ctx):
    return pharmacy_post_candidates.record(db, body.get("candidates") or [], actor=ctx.actor)


def _write_post_candidate_decide(db, body, op, ctx):
    return pharmacy_post_candidates.decide(db, int(body["candidate"]), body["decision"], actor=ctx.actor)


def _read_facility_rx_calendar(db, params, ctx):
    return pharmacy_facility_rx_calendar.calendar(db, int(params["facility"]), today=params.get("today") or "")


def _read_post_candidates(db, params, ctx):
    patient = params.get("patient")
    return pharmacy_post_candidates.open_items(db, patient_id=int(patient) if patient else None)


def _read_visit_windows(db, params, ctx):
    return pharmacy_visit_windows.required(db, ctx.registry, today=params.get("today") or "",
                                           period_end=params.get("period_end") or "9999-12-31")


def _read_duration_stats(db, params, ctx):
    since = params.get("since")
    until = params.get("until")
    return pharmacy_duration_stats.durations(db, since=float(since) if since else None,
                                             until=float(until) if until else None)


def _read_dose_timing(db, params, ctx):
    import time as _time
    today = params.get("today") or _time.strftime("%Y-%m-%d")
    facility = _optional_id(params.get("facility"))
    return pharmacy_dose_timing.concentration(db, facility_id=facility, today=today)


def _read_requirements(db, params, ctx):
    return {"requirements": requirements.check(db, ctx.registry, _id(params.get("patient")),
                                               params.get("month") or "",
                                               patients=homecare_links.in_scope_patient_ids(db, ctx.allowed))}


def _read_building_candidates(db, params, ctx):
    # ``candidate`` is a patient key the central scan cannot see; guard it explicitly (#1206).
    if "candidate" in params:
        homecare_links.require_patient_scope(db, _id(params["candidate"]), ctx.allowed)
        return {"pair": requirements.building_pair(db, _id(params.get("patient")), _id(params["candidate"]))}
    return {"candidates": requirements.building_candidates(db, _id(params.get("patient")),
                                                           patients=homecare_links.in_scope_patient_ids(db, ctx.allowed))}


def _read_filing(db, params, ctx):
    return {"filing": requirements.filing_state(db, ctx.registry)}


def _read_contact_document_draft(db, params, ctx):
    return {"draft": requirements.contact_document_draft(db, ctx.registry)}


def _read_joint_multi_confirmations(db, params, ctx):
    patient_id = _id(params.get("patient"))
    visit_id = _optional_id(params.get("visit"))
    if visit_id is not None:
        homecare_links.require_row_patient_scope(db, "visits", "visit_id", visit_id, ctx.allowed)
    return {"items": requirements.joint_multi_confirmations_for_patient(db, patient_id, visit_id=visit_id),
            "sources": dict(requirements.PHYSICIAN_VISIT_SOURCES)}


def _read_facility_standards(db, params, ctx):
    end_date = params.get("end") or None
    start_date = params.get("start") or None
    result = pharmacy_statistics.facility_standards(db, end_date=end_date, start_date=start_date)
    if params.get("layout") != "separate":
        result = pharmacy_statistics.legacy_facility_display(result)
    return {"standards": result}


def _read_visit_counts(db, params, ctx):
    import pharmacy_module  # deferred: the module declaration imports this api
    return {"counts": counting.month_counts(db, pharmacy_module.MODULE, _id(params.get("patient")),
                                            params.get("month") or "")}


def _read_coverages(db, params, ctx):
    patient = _id(params.get("patient"))
    return {"items": coverages.for_patient(db, patient), **care_reviews.panel(db, patient),
            "kinds": coverages.KINDS, "methods": coverages.METHODS, "care_levels": list(coverages.CARE_LEVELS)}


def _read_coverage_on(db, params, ctx):
    patient, day = _id(params.get("patient")), params.get("date")
    if not calendar_date(day):
        raise ValueError("bad_request")
    return {"coverage": coverages.on_day(db, patient, day), "billing": care_reviews.of_patient(db, patient, day)}


def _read_visit_tasks(db, params, ctx):
    visit_id = _id(params.get("visit"))
    row = visits.visit(db, visit_id)
    visit_tasks.attach(db, [row])
    return {"visit_id": visit_id, "patient_id": row["patient_id"], "version": row["version"],
            "visit_tasks": row["visit_tasks"], "items": visit_tasks.history(db, visit_id)}


def _read_outstanding(db, params, ctx):
    return visit_tasks.outstanding(db, params, allowed=ctx.allowed)


def _read_care_holds(db, params, ctx):
    return care_reviews.holds(db, params, allowed=ctx.allowed)


def _read_visit_candidates(db, params, ctx):
    rx = _id(params.get("prescription_id"))
    review = {"expected_version": _id(params["expected_version"])} if "expected_version" in params else {}
    return {"candidates": pharmacy_visit_candidates.candidates(db, ctx.registry, rx, **review)}


def _read_holiday_prep(db, params, ctx):
    start, end = params.get("start") or "", params.get("end") or ""
    if not calendar_date(start) or not calendar_date(end) or start > end:
        raise ValueError("bad_request")
    detail = params.get("detail")
    if detail not in (None, "", "reasons"):
        raise ValueError("bad_request")
    prep = (pharmacy_holiday_prep.due_during_detail if detail == "reasons" else pharmacy_holiday_prep.due_during)(db, start, end)
    homecare_links.drop_out_of_scope(db, ctx.allowed, prep["patients"], prep["uncomputable"])
    return {"prep": prep}


def _read_expected_overdue(db, params, ctx):
    overdue = pharmacy_holiday_prep.overdue(db, visits.site_today())
    homecare_links.drop_out_of_scope(db, ctx.allowed, overdue["patients"], overdue["uncomputable"],
                                     overdue["upcoming"], overdue["past_by_source"])
    fill_basis.attach_reception(db, [*overdue["upcoming"], *overdue["past_by_source"]], sources.group_key)
    return {"overdue": overdue}


def _read_previsit_sheet(db, params, ctx):
    part = params.get("part")
    if part not in (None, "primary", "prescription_diff"):
        raise ValueError("bad_request")
    patient = _id(params.get("patient"))
    target = previsit.comparison_visit(db, patient, params, ctx.allowed)
    return {"sheet": previsit.sheet(db, patient, diff_only=part == "prescription_diff",
                                    primary=part == "primary", target=target)}


def _read_expected_next(db, params, ctx):
    patient_id = params.get("patient_id")
    if not patient_id:
        raise ValueError("bad_request")
    patient_id = _id(patient_id)
    return {"patient_id": patient_id, **pharmacy_expected.forecast_details(db, patient_id)}


def _pharmacy_visit(db, params, ctx):
    visit_id = _id(params.get("visit"))
    homecare_links.require_row_patient_scope(db, "visits", "visit_id", visit_id, ctx.allowed)
    visit = visits.visit(db, visit_id)
    if ("patient" in params and _id(params["patient"]) != visit["patient_id"]
            or not visit["kind"].startswith("pharmacy.") or visits.is_errand(visit["kind"])):
        raise ValueError("not_found")
    return visit


def _read_visit_choices(db, params, ctx):
    return pharmacy_visit_choices.for_visit(db, _pharmacy_visit(db, params, ctx))


def _read_conversation_marks(db, params, ctx):
    visit = _pharmacy_visit(db, params, ctx)
    if _id(params.get("patient")) != visit["patient_id"]:
        raise ValueError("not_found")
    if "memo" in params:
        return pharmacy_memo_draft.memo_marks(db, visit, _id(params["memo"]))
    return pharmacy_conversation.conversation_marks(db, visit, _id(params.get("audio")), _id(params.get("version")),
                                                    actor_context=ctx.actor_context)


def _read_visit_records(db, params, ctx):
    patient_id = _id(params.get("patient_id"))
    visit_id = record_id = None
    if "record_id" in params:
        if "visit" in params:
            raise ValueError("bad_request")
        # A historical record remains readable after its visit has changed kind.
        record_id = _id(params["record_id"])
        homecare_links.require_row_patient_scope(db, "pharmacy_visit_records", "record_id", record_id, ctx.allowed)
    elif "visit" in params:
        visit = _pharmacy_visit(db, params, ctx)
        if visit["patient_id"] != patient_id:
            raise ValueError("not_found")
        visit_id = visit["visit_id"]
    writer = None
    if "verify_writer" in params:
        if visit_id is None:
            raise ValueError("bad_request")
        writer = _id(params["verify_writer"])
        signed_in = (ctx.actor_context or {}).get("staff_id")
        if signed_in is not None and signed_in != writer:
            raise ValueError("auth_required")
        require_actor(db, writer)
    rows = records_reports.of_patient(db, patient_id, visit_id=visit_id, record_id=record_id)
    result = {"records": rows, "limits": records_reports.TEXT_LIMITS}
    if writer is not None:
        result["saved_by_actor"] = len(rows) == 1 and records_reports.draft_saved_by(db, rows[0], writer)
    return result


def _read_chart_copy(db, params, ctx):
    """訪問記録1件の薬歴への写しの状態。文は返さない（文は chart-copy.text が出力の記録と一緒に返す）。"""
    record_id = _id(params.get("id"))
    return {"record": chart_copy.state(db, record_id)}


def _read_visit_record_revisions(db, params, ctx):
    return {"revisions": records_reports.revisions(db, _id(params.get("id")))}


def _read_visit_report_materials(db, params, ctx):
    key = _id(params.get("record_id"))
    options = {}
    if params.get("preview") == "1":
        options["preview_actor"] = _document_action_actor(db, ctx, params.get("actor"), "visit-report.prepare")
    return visit_report_set.materials(db, ctx.registry, key, allowed=ctx.allowed, **options)


def _read_reports(db, params, ctx):
    patient_id = _id(params.get("patient_id"))
    if params.get("preview") == "1":
        _document_action_actor(db, ctx, params.get("actor"), "report.draft")
        return {"preview": records_reports.preview_report(
            db, _id(params.get("record_id")), patient_id=patient_id, allowed=ctx.allowed,
            expected_record_version=_id(params.get("record_version")),
            expected_visit_version=_id(params.get("visit_version")))}
    summary = params.get("summary") == "1"
    data = {"reports": records_reports.reports_of_patient(db, patient_id, summary=summary)}
    if summary:
        data.update(methods=records_reports.METHODS, kinds=records_reports.RECIPIENTS,
                    note_limit=records_reports.PROVIDED_NOTE_LIMIT, recipient_limit=records_reports.RECIPIENT_LIMIT)
    return data


def _read_report_document(db, params, ctx):
    selected = "patient_id" in params or "version" in params
    return {"document": records_reports.render_report_html(
        db, _id(params.get("id")), patient_id=_id(params.get("patient_id")) if selected else None,
        expected_version=_id(params.get("version")) if selected else None)}


def _document_action_actor(db, ctx, selected, action):
    """Check the corresponding action's launch ceiling and operator on the paper's read snapshot."""
    import homecare_auth
    import homecare_settings

    actor = _id(selected)
    session = ctx.actor_context or {}
    if session.get("auth_method") == "session" and session.get("staff_id") != actor:
        raise ValueError("actor_required")
    with homecare_auth.bounded(homecare_settings.launch_level(db, ctx.registry, ctx.actor_context)):
        homecare_auth.require_level(WRITES[action]["level"])
    require_actor(db, actor)
    return actor


def _plan_print_actor(db, params, ctx):
    if "issue_key" in params or "plan_id" not in params or "version" not in params:
        raise ValueError("bad_request")
    return _document_action_actor(db, ctx, params["print_actor"], "care-plan-document.issue")


def _read_care_plan_document(db, params, ctx):
    patient_id = params.get("patient_id")
    if not patient_id:
        raise ValueError("bad_request")
    proof = {"print_actor": _plan_print_actor(db, params, ctx)} if "print_actor" in params else {}
    if "issue_key" in params:
        actor = (ctx.actor_context or {}).get("staff_id") or _id(params.get("actor"))
        return {"receipt": plan_document.issue_status(
            db, _id(patient_id), _id(params.get("plan_id")), _id(params.get("version")), actor, params["issue_key"])}
    return {**proof, "document": plan_document.render_html(
        db, ctx.registry, _id(patient_id), allowed=ctx.allowed, use_draft=params.get("draft") == "1",
        plan_id=_id(params["plan_id"]) if "plan_id" in params else None,
        expected_version=_id(params["version"]) if "version" in params else None)}


def _read_care_plan_materials(db, params, ctx):
    patient_id = _id(params.get("patient"))
    if params.get("summary") == "1":
        return {"available": plan_document.material_availability(db, patient_id)}
    if params.get("summary") == "review":
        return {"materials": plan_document.review_materials(db, patient_id, registry=ctx.registry)}
    return {"materials": plan_document.draft_materials(db, ctx.registry, patient_id)}


def _read_care_plans(db, params, ctx):
    patient_id = params.get("patient_id")
    if not patient_id:
        raise ValueError("bad_request")
    pid = _id(patient_id)
    return {"plans": care_plans.of_patient(db, pid), "current": care_plans.current(db, pid),
            "limits": care_plans.TEXT_LIMITS,
            "review": care_plans.review_status(db, pid),
            "contact_document": requirements.contact_document_status(db, ctx.registry, pid)}


def _read_care_plan_revisions(db, params, ctx):
    plan_id = _id(params.get("id"))
    if "version" in params or "patient_id" in params or "revision_id" in params:
        care_plans.versioned(db, plan_id, _id(params.get("version")), patient_id=_id(params.get("patient_id")))
    if "revision_id" in params:
        revision = care_plans.revision(db, plan_id, _id(params.get("revision_id")))
        return {"revision": revision, "outputs": plan_document.revision_outputs(db, revision)}
    return {"revisions": care_plans.revisions(db, plan_id)}


def _read_care_plan_review(db, params, ctx):
    # 比較元は選択した計画。処方の比較と、その計画の更新後に新規作成した訪問記録を分けて返す。
    plan_id = _id(params.get("id"))
    if "version" in params or "patient_id" in params:
        base = care_plans.versioned(db, plan_id, _id(params.get("version")), patient_id=_id(params.get("patient_id")))
    else:
        base = care_plans.get(db, plan_id)
    patient_id = base["patient_id"]
    current = copying.newest_comparable(db, patient_id)
    if current is not None:
        diff = copying.comparison(db, current)
    elif prescriptions.for_patient(db, patient_id, limit=1):
        diff = {"prescription_diff": "比較できる定期の処方がありません。"}
    else:
        diff = {"prescription_diff": "処方は未登録です。"}
    since = base["updated_at"]
    highlights = []
    for row in records_reports.of_patient(db, patient_id):
        if row["created_at"] <= since:
            continue
        bits = [f"{label}: {row[field]}" for field, label in
                (("adherence", "服薬"), ("condition_change", "体調"), ("leftover", "残薬"), ("guidance", "指導"))
                if row[field]]
        if row["leftover_none"]:
            bits.append("残薬なしを確認")
        highlights.append({"record_id": row["record_id"], "visit_id": row["visit_id"],
                           "status": row["status"], "visit_date": row["visit_date"], "start_time": row["start_time"],
                           "created_at": row["created_at"], "summary": "。".join(bits) or "記入なし"})
    result = {"base": base, **diff, "record_highlights": highlights}
    # C1 (#1583): P2 課題・O2 未評価介入は利用時のみオンデマンドで返す。計画単独の開始を妨げない。
    if params.get("include_problems") == "1":
        result["problems"] = problems.list_problems(db, {"patient": patient_id, "status": "tracking"}, ctx)
    if params.get("include_outcomes") == "1":
        pending = pharmacy_outcomes.read(db, {"patient": patient_id, "filter": "pending", "offset": 0}, ctx)
        result["pending_outcomes"] = {
            "count": pending["count"],
            "more": pending["more"],
            "items": [{k: row[k] for k in ("inquiry_id", "inquiry_version", "target_drug", "content", "sent_at", "status")}
                      for row in pending["items"]],
        }
    return result


def _read_staff_week_counts(db, params, ctx):
    import pharmacy_module
    week = params.get("week") or ""
    if not calendar_date(week):
        raise ValueError("bad_request")
    try:
        return {"counts": counting.staff_week_counts(db, pharmacy_module.MODULE, week)}
    except OverflowError as error:
        raise ValueError("bad_request") from error


def _read_count_exceptions(db, params, ctx):
    return {"items": count_exceptions.for_patient(db, _id(params.get("patient")))}


def _read_period_end(db, params, ctx):
    # The one calculation: start + days - 1. The screen shows it as the initial value; only people save dates.
    return {"ended_on": prescriptions.period_end(params.get("started_on") or None, _maybe_int(params.get("days")))}


# The office lists show this many rows, newest prescription first; one more row is read to tell a cut list apart.
OFFICE_LIST_LIMIT = 200


def _office_list(rows):
    rows = [dict(row) for row in rows]
    return rows[:OFFICE_LIST_LIMIT], len(rows) > OFFICE_LIST_LIMIT


def _read_discharge(db, params, ctx):
    if params.get("part") == "care-transitions":
        return pharmacy_care_transitions.read(db, params, ctx)
    if {"part", "prescription", "position", "through", "current", "current_version", "revision"} & params.keys():
        raise ValueError("bad_request")
    return pharmacy_discharge.read(db, params, ctx)


def _read_residuals(db, params, ctx):
    visit = _optional_id(params.get("visit"))
    patient = _id(params.get("patient"))
    if params.get("part") == "evidence":
        session = ctx.actor_context or {}
        actor = session.get("staff_id")
        if (set(params) - {"part", "patient", "prescription", "actor", "reconcile"}
                or params.get("reconcile", "1") not in ("0", "1")
                or "actor" in params and (session.get("auth_method") != "session" or _id(params["actor"]) != actor)):
            raise ValueError("bad_request")
        return pharmacy_residual_evidence.read(db, patient, _id(params.get("prescription")), allowed=ctx.allowed,
                                               actor=None if params.get("reconcile") == "0" else actor)
    result = residuals.listing(db, patient, visit, params)
    if visit is not None and "supply" in params:
        result["supply"] = supply_observations.of_visit(db, patient, visit)
    return result


def _read_residual_history(db, params, ctx):
    key = _id(params.get("item_key"))
    return residuals.history(db, key, params)


def _read_inquiries(db, params, ctx):
    return inquiries.listing(db, _id(params.get("patient")), params)


def _paper_rx(db, params):
    rx = _id(params.get("prescription"))
    patient = _id(params.get("patient"))
    if not db.execute("SELECT 1 FROM pharmacy_prescriptions WHERE prescription_id=? AND patient_id=?",
                      (rx, patient)).fetchone():
        raise ValueError("not_found")
    return patient, rx


def _read_rx_inquiries(db, params, ctx):
    patient, rx = _paper_rx(db, params)
    return inquiries.listing(db, patient, params, rx)


def _read_rx_receipts(db, params, ctx):
    _, rx = _paper_rx(db, params)
    return receipts.listing(db, params, allowed=ctx.allowed, pending=False, prescription=rx, registry=ctx.registry)


def _read_inquiry_timeline(db, params, ctx):
    return inquiries.timeline(db, params.get("patient"), params.get("from"), params.get("to"))


def _read_receipts(db, params, ctx):
    if "id" in params or "version" in params:
        if params.keys() - {"patient", "id", "version", "scope", "actor"}:
            raise ValueError("bad_request")
        patient, receipt, version = (_id(params.get(key)) for key in ("patient", "id", "version"))
        actor = (ctx.actor_context or {}).get("staff_id") or _optional_id(params.get("actor"))
        if actor is not None:
            require_actor(db, actor)
        selected = homecare_scope.visit_filter(db, params.get("scope", "all"), actor=actor)
        if selected is not None and patient not in selected:
            return {"items": []}
        return receipts.entry_candidate(db, patient, receipt, version)
    return receipts.listing(db, params, allowed=ctx.allowed, pending=False, registry=ctx.registry)


def _read_pending_receipts(db, params, ctx):
    return receipts.listing(db, params, allowed=ctx.allowed, pending=True, registry=ctx.registry)


def _read_receipt_entry_backlog(db, params, ctx):
    return receipts.entry_backlog(db, params, allowed=ctx.allowed, actor_context=ctx.actor_context)


def _read_missing_starts(db, params, ctx):
    clause, values = homecare_links.scope_clause(db, ctx.allowed, "p.patient_id")
    items, truncated = _office_list(db.execute(
        "SELECT p.patient_id, pa.name, p.prescription_id, p.version, p.issued_on, p.institution FROM pharmacy_prescriptions p "
        "JOIN patients pa ON pa.patient_id=p.patient_id "
        f"WHERE {prescriptions.EFFECTIVE} AND EXISTS (SELECT 1 FROM pharmacy_prescription_lines l "
        "WHERE l.prescription_id=p.prescription_id AND l.started_on IS NULL) " + clause +
        "ORDER BY p.issued_on DESC, p.prescription_id DESC LIMIT ?", (*values, OFFICE_LIST_LIMIT + 1)))
    return {"items": items, "truncated": truncated, "limit": OFFICE_LIST_LIMIT}


def _read_pending_periods(db, params, ctx):
    # Prescriptions a pharmacist has not confirmed yet; ``missing_start`` tells the ones that need a start first.
    clause, values = homecare_links.scope_clause(db, ctx.allowed, "p.patient_id")
    items, truncated = _office_list(db.execute(
        "SELECT p.patient_id, pa.name, p.prescription_id, p.issued_on, p.institution, "
        "EXISTS (SELECT 1 FROM pharmacy_prescription_lines l WHERE l.prescription_id=p.prescription_id "
        "AND l.started_on IS NULL) AS missing_start FROM pharmacy_prescriptions p "
        "JOIN patients pa ON pa.patient_id=p.patient_id "
        f"WHERE {prescriptions.EFFECTIVE} AND p.period_confirmed_at IS NULL " + clause +
        "ORDER BY p.issued_on DESC, p.prescription_id DESC LIMIT ?", (*values, OFFICE_LIST_LIMIT + 1)))
    for item in items:
        item["missing_start"] = bool(item["missing_start"])
    return {"items": items, "truncated": truncated, "limit": OFFICE_LIST_LIMIT}


def _read_usage_review(db, params, ctx):
    # Historical rows with no kind: keep the original wording and never derive a proposed prescription.
    # Stored positions may have gaps. Count all lines in this edition, including classified ones.
    clause, values = homecare_links.scope_clause(db, ctx.allowed, "p.patient_id")
    rows, truncated = _office_list(db.execute(
        "SELECT l.prescription_id, p.version, l.position, l.drug_name, l.dose, l.usage, p.patient_id, pa.name, "
        "p.issued_on, p.institution, (SELECT COUNT(*) FROM pharmacy_prescription_lines prior "
        "WHERE prior.prescription_id=l.prescription_id AND prior.position<=l.position) AS line_number "
        "FROM pharmacy_prescription_lines l JOIN pharmacy_prescriptions p ON p.prescription_id=l.prescription_id "
        "JOIN patients pa ON pa.patient_id=p.patient_id "
        f"WHERE l.line_kind='' AND {prescriptions.EFFECTIVE} " + clause +
        "ORDER BY p.issued_on DESC, p.prescription_id DESC, l.position LIMIT ?", (*values, OFFICE_LIST_LIMIT + 1)))
    return {"items": rows, "truncated": truncated, "limit": OFFICE_LIST_LIMIT}


def _read_sources(db, params, ctx):
    patient = params.get("patient")
    inside = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    if params.get("purpose") == "entry":
        # Opening the editor does not need the office-wide pairwise merge analysis.
        patient_id = _id(patient)
        return {**({"prn_interval_minutes": True} if pharmacy_instructions.PRN_INTERVAL_MINUTES_ENABLED is True else {}),
                "items": sources.for_office(db, patients=inside),
                "patient_items": sources.for_patient(db, patient_id),
                "institutions": sources.institution_names(db, patient_id)}
    return {"items": sources.for_office(db, patients=inside),
            "patient_items": sources.for_patient(db, _id(patient)) if patient not in (None, "") else [],
            "candidates": [] if inside is not None else sources.candidates(db)}


def _read_drug_search(db, params, ctx):
    # The adoption screen can also look up items unavailable for electronic prescribing.
    if params.get("prescription") not in (None, "1"):
        raise ValueError("bad_request")
    return drug_search.search(db, drug_search.config(), params.get("q"),
                              patients=homecare_links.in_scope_patient_ids(db, ctx.allowed),
                              prescription=params.get("prescription") == "1")


def _read_adopted_drugs(db, params, ctx):
    return adopted.listing(db, drug_search.config())


def _read_checklist(db, params, ctx):
    return pharmacy_checklist.listing(db)


def _write_checklist_decide(db, body, op, ctx):
    return {"record": pharmacy_checklist.decide(db, body.get("values"), actor=ctx.actor,
                                                staff_id=ctx.staff_id, registry=ctx.registry)}


def _read_read_mappings(db, params, ctx):
    # The texts come from patients' codes: only the whole office sees the office's list.
    if ctx.allowed is not None:
        raise ValueError("project_not_allowed")
    return read_mappings.listing(db)


def _read_usage_presets(db, params, ctx):
    return usage_presets.listing(db, patients=homecare_links.in_scope_patient_ids(db, ctx.allowed))


def _read_usage_candidates(db, params, ctx):
    # A local shorthand number and an official code are independent, even if their labels match.
    if params.get("master") not in (None, "1"):
        raise ValueError("bad_request")
    form = params.get("form", "")
    if not isinstance(form, str) or form and form not in directions.FORMS:
        raise ValueError("bad_request")
    # Keep validation for earlier callers without considering a patient's history in the result.
    patient_id = _optional_id(params.get("patient_id"))
    rp_index = _optional_id(params.get("rp_index"))
    _optional_id(params.get("exclude_id"))
    if patient_id is not None and rp_index is not None:
        records_get(db, "patient", patient_id)
    query = params.get("q")
    result = usage_presets.candidates(db, query)
    result["master"] = {"edition": usage_master.EDITION, "items": usage_master.search(query, form=form),
                        "listed": usage_master.is_listed(query)}
    return result


def _copy_selection(params):
    position = params.get("position")
    return _id(params.get("id")), params.get("format"), None if position in (None, "") else _id(position)


def _read_prescription_copy(db, params, ctx):
    prescription_id, fmt, position = _copy_selection(params)
    homecare_links.require_row_patient_scope(db, "pharmacy_prescriptions", "prescription_id", prescription_id, ctx.allowed)
    return copying.review(db, prescription_id, fmt, position)


def _read_entry_stats(db, params, ctx):
    return {"items": pharmacy_entry_stats.summary(db, _id(params.get("actor")), ctx.allowed)}


def _read_prep_changes(db, params, ctx):
    return pharmacy_prep.changes(db, _id(params.get("patient_id")), _id(params.get("limit", 20)))


def _read_prep_defaults(db, params, ctx):
    return {"items": pharmacy_prep.defaults(db, _id(params.get("patient_id")))}


def _write_prep_default(db, body, op, ctx):
    return {"record": pharmacy_prep.save(db, _id(body.get("patient")), body, actor=ctx.actor)}


def _read_dispensing_order(db, params, ctx):
    if params.get("part") == "handoff":
        return handoff_read.detail(db, params, ctx)
    return order_review.review_detail(db, params, ctx)


def _read_prescriptions(db, params, ctx):
    if params.get("part") == "dispensing-handoff":
        return handoff_read.resolve(db, params, ctx)
    if params.get("part") == "source-comparison":
        return pharmacy_source_comparison_loader.read(db, params, ctx)
    patient_id = _id(params.get("patient"))
    if params.get("part") == "cause-targets":
        # The visit editor's chooser needs only effective headers and the version the operator saw.
        result = page(lambda limit, offset: prescriptions.effective_for_patient(
            db, patient_id, limit=limit, offset=offset), params, size=20)
        return {"items": [{"prescription_id": row["prescription_id"], "version": row["version"],
                           "issued_on": row["issued_on"], "institution": row["institution"],
                           "drug_name": next((line.get("drug_name") for line in row["lines"] if line.get("drug_name")), "")}
                          for row in result["items"]],
                "more": result["more"]}
    if params.get("part") in ("medication-changes", "previous-regular"):
        if "actor" in params:
            # 常駐時に HTTP 層が追加した職員だけを、薬の照合条件から外す。
            session = ctx.actor_context or {}
            if session.get("auth_method") != "session" or _id(params["actor"]) != session.get("staff_id"):
                raise ValueError("bad_request")
            params = {key: value for key, value in params.items() if key != "actor"}
        return pharmacy_medication_review.read(db, patient_id, params)
    if {"regular_window", "issued_on", "current", "current_version"} & params.keys():
        raise ValueError("bad_request")
    residual = params.get("residual") == "1"
    instruction_options = {"include_empty_instructions": True} if residual else {"include_instruction_state": True}
    if "id" in params:
        record = prescriptions.prescription(db, _id(params["id"]), for_review=True, **instruction_options)
        if record["patient_id"] != patient_id:
            raise ValueError("not_found")
        result = {"items": [record], "more": False}
    else:
        result = page(lambda limit, offset: prescriptions.for_patient(
            db, patient_id, limit=limit, offset=offset, **instruction_options), params, size=20)
    if "id" not in params or params.get("revision") == "1":
        # Corrections and voids increment the version. Prescriptions are never moved
        # between patients or deleted. Read the revision in the same snapshot as the page.
        result["history_revision"] = str(db.execute(
            "SELECT COALESCE(SUM(version),0) FROM pharmacy_prescriptions WHERE patient_id=?",
            (patient_id,)).fetchone()[0])
    dispensing_api.attach_prescription_reviews(db, patient_id, result["items"], params, ctx)
    inquiries.attach_counts(db, patient_id, result["items"])
    rx_products.attach_product_units(result["items"])
    # Keep the original lines round-trippable. Do not attach hints to the saved instruction.
    if residual:
        residuals.attach_day_reasons(db, patient_id, result["items"])
    for record in result["items"]:
        masters = usage_master.direction_masters(record["lines"])
        if masters:
            record["direction_masters"] = masters
    if params.get("previous") == "1":
        used = params.get("used", "")
        if not isinstance(used, str):
            raise ValueError("bad_request")
        ids = {_id(token) for token in used.split(",")} if used else set()
        result.update(sources.previous_choices(db, patient_id, used=ids))
    return result


def _read_cooperation_enrollment(db, params, ctx):
    pid = _id(params.get("patient"))
    return {"record": cooperation.enrollment_of(db, pid),
            "contact_document": requirements.contact_document_status(db, ctx.registry, pid)}


def _read_cooperation_enrollments(db, params, ctx):
    items = cooperation.list_enrollments(db, status=params.get("status") or None)
    homecare_links.drop_out_of_scope(db, ctx.allowed, items)
    return {"items": items}


def _read_cooperation_profile(db, params, ctx):
    patient_id = _id(params.get("patient"))
    record = cooperation.profile_of(db, patient_id)
    return {"record": record, "missing": cooperation.missing_profile_items(record),
            "patient_proposals": cooperation.patient_blank_proposals(db, patient_id),
            "patient_version": records_get(db, "patient", patient_id)["version"]}


def _patient_record_filter(params):
    """A link to one record must never turn a patient's history into an office-wide read."""
    patient_id = _optional_id(params.get("patient"))
    if "id" in params:
        if patient_id is None:
            raise ValueError("bad_request")
        return {"patient_id": patient_id, "record_id": _id(params["id"])}
    return {"patient_id": patient_id}


def _cooperation_page(db, params, ctx, fetch, *, revision=None, **filters):
    filters.update(_patient_record_filter(params))
    inside = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    result = page(lambda limit, offset: fetch(db, patient_ids=inside,
                                              limit=limit, offset=offset, **filters), params, size=50)
    if revision is not None:
        result["history_revision"] = revision(db, inside)
    return result


def _read_cooperation_cases(db, params, ctx):
    status = params.get("status") or None
    office_queue = status in cooperation.OPEN_CASE_STATUSES and not params.get("patient") and not params.get("month")
    return _cooperation_page(db, params, ctx, cooperation.list_cases,
                             revision=cooperation.open_case_revision if office_queue else None,
                             status=status, month=params.get("month") or None)


def _read_cooperation_case(db, params, ctx):
    case_id = _id(params.get("id"))
    return {"record": cooperation.case(db, case_id), "events": cooperation.events_for_case(db, case_id)}


def _read_cooperation_events(db, params, ctx):
    return page(lambda limit, offset: cooperation.events_for_patient(
        db, _id(params.get("patient")), limit=limit, offset=offset), params, size=20)


def _read_cooperation_events_unlinked(db, params, ctx):
    visible = {row["project_id"] for row in (ctx.mcs_patients() if ctx.mcs_patients is not None else [])
               if row.get("project_id") is not None}
    return page(lambda limit, offset: cooperation.list_unlinked_events(
        db, visible_projects=visible, limit=limit, offset=offset), params, size=50)


def _read_cooperation_contacts(db, params, ctx):
    return _cooperation_page(db, params, ctx, cooperation.list_contacts)


def _read_cooperation_incidents(db, params, ctx):
    return _cooperation_page(db, params, ctx, cooperation.list_incidents)


def _read_cooperation_amount_suggestion(db, params, ctx):
    amount = cooperation.suggested_base_amount(params.get("category") or "unknown", params.get("time_band") or "unknown")
    return {"amount": amount}


def _read_cooperation_settlement(db, params, ctx):
    inside = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    return cooperation.settlement_rows(db, params.get("month") or "", patient_ids=inside)


def _read_cooperation_performance(db, params, ctx):
    month = params.get("month") or ""
    report = cooperation.performance_report(db, month, months=_months(params.get("months")),
                                            patient_ids=homecare_links.in_scope_patient_ids(db, ctx.allowed))
    # The draft is the office-wide document the template route refuses in a restricted launch (#1206).
    return {"record": report, "text": cooperation.performance_text(report) if ctx.allowed is None else None}


def _require_incident_patient(db, incident_id, allowed):
    """Refuse an incident without a patient in a restricted launch, as its list already leaves it out (#1206)."""
    if allowed is not None and incident_id is not None and cooperation.incident(db, incident_id)["patient_id"] is None:
        raise ValueError("project_not_allowed")


def _read_cooperation_template(db, params, ctx):
    kind = params.get("kind") or ""
    if kind not in templates.KINDS:
        raise ValueError("bad_request")
    # Office-level copy-out documents are never produced piecemeal: a scoped launch would list only its
    # in-scope rows, and a partial confirmation or periodic report reads as the whole month (#1206).
    if ctx.allowed is not None and kind in {"settlement", "performance_report"}:
        raise ValueError("project_not_allowed")
    for table, key, param in (("pharmacy_cooperation_cases", "case_id", "case"),
                              ("pharmacy_cooperation_direct_contacts", "contact_id", "contact"),
                              ("pharmacy_cooperation_incidents", "incident_id", "incident")):
        homecare_links.require_row_patient_scope(db, table, key, _optional_id(params.get(param)), ctx.allowed)
    _require_incident_patient(db, _optional_id(params.get("incident")), ctx.allowed)
    if kind == "incident_report" and ("patient" in params or "version" in params):
        patient = _id(params.get("patient"))
        incident = _id(params.get("incident"))
        version = _id(params["version"]) if "version" in params else None
        text = cooperation.incident_report_text(db, incident, patient_id=patient, expected_version=version)
        return {"kind": kind, "label": templates.KINDS[kind], "text": text,
                "patient_id": patient, "incident_id": incident, "version": version}
    patientless = {"settlement", "performance_report", "incident_report"}
    return {"kind": kind, "label": templates.KINDS[kind],
            "text": templates.render(db, kind,
                                     patient_id=None if kind in patientless else _id(params.get("patient")),
                                     case_id=_optional_id(params.get("case")),
                                     contact_id=_optional_id(params.get("contact")),
                                     incident_id=_optional_id(params.get("incident")),
                                     month=params.get("month") or None,
                                     months=_months(params.get("months")))}


def _read_episodes(db, params, ctx):
    if "visit" in params:
        visit = _id(params["visit"])
        patient_id = _id(params["patient"]) if "patient" in params else None
        entry = episodes.episode_of_visit(db, visit, patient_id=patient_id)
        if entry and patient_id is None:
            homecare_links.require_patient_scope(db, entry["patient_id"], ctx.allowed)
        return {"episode": entry}
    patient = params.get("patient")
    if patient in (None, ""):
        raise ValueError("bad_request")
    return page(lambda limit, offset: episodes.episodes_of_patient(
        db, _id(patient), limit=limit, offset=offset), params, size=50)


def _read_work_items(db, params, ctx):
    episode = _optional_id(params.get("episode"))
    if "before" in params and "offset" in params:
        raise ValueError("bad_request")
    before = _id(params["before"]) if "before" in params else None
    filters = _patient_record_filter(params)
    if "on" in params:
        if "record_id" not in filters or not calendar_date(params["on"]):
            raise ValueError("bad_request")
        filters["visit_date"] = params["on"]
    inside = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    assignee = params.get("assignee")
    # One read answers one list: the unfinished work up to a day, the finished visits up to it without a confirmed
    # record, or the work finished on one day.
    board = {"through", "completed_on"} & params.keys()
    if len(board) > 1 or "through" not in board and {"order", "overdue", "unrecorded"} & params.keys():
        raise ValueError("bad_request")
    if params.get("order", "due") != "due" or any(params.get(key, "1") != "1" for key in ("overdue", "unrecorded")):
        raise ValueError("bad_request")
    if "unrecorded" in params and {"patient", "id", "on", "episode", "status", "before", "order", "overdue"} & params.keys():
        raise ValueError("bad_request")
    for key in board:
        if not calendar_date(params[key]):
            raise ValueError("bad_request")
        filters[key] = params[key]
    if "completed_on" in board:
        filters["order"] = "completed"
    if "order" in params:
        filters["order"] = "due"
    if "overdue" in params:
        filters["overdue_on"] = params["through"]
    if board:
        inside = homecare_links.compose_scope(inside, homecare_scope.visit_filter(
            db, params.get("scope", "all"), actor=_optional_id(params.get("actor"))))

    assignee = "none" if assignee == "none" and "through" in params else _optional_id(assignee)

    def fetch(limit, offset):
        if "unrecorded" in params:
            return pharmacy_visit_marks.unrecorded(db, through=params["through"], patient_ids=inside, assignee=assignee,
                                                   limit=limit, offset=offset)
        return episodes.work_items(
            db,
            patient_ids=inside, **filters,
            episode_id=episode,
            status=params.get("status") or None,
            assignee=assignee, before=before, limit=limit, offset=offset)
    result = page(fetch, params, size=episodes.PAGE_SIZE)
    if "through" in params:
        result["history_revision"] = homecare_scope.ledger_version(db)
    if "order" in params:
        result["totals"] = episodes.work_totals(db, through=params["through"], patient_ids=inside)
    elif not {"offset", "completed_on", "unrecorded"} & params.keys():
        result["next_before"] = result["items"][-1]["work_item_id"] if result["more"] else None
    return result


def _read_drug_timeline(db, params, ctx):
    return {"timeline": drug_timeline.timeline(db, _id(params.get("patient")), start=params.get("from"),
                                               end=params.get("to"))}


def _read_drug_timeline_inquiries(db, params, ctx):
    return drug_timeline.near_inquiries(db, _id(params.get("patient")), params.get("day"))


# References shared by several routes. The request can only supply the row id.
_INQUIRY_REF = ("id", "pharmacy_inquiries", "inquiry_id", False)
_RESIDUAL_REF = ("item_key", "pharmacy_residual_items", "item_key", False)
_USE_REFS = (_RESIDUAL_REF, ("prescription", "pharmacy_prescriptions", "prescription_id", False))
_RECONCILE_REFS = (("read_source_id", "pharmacy_dispensing_sources", "read_source_id", False),
                   ("prescription_id", "pharmacy_prescriptions", "prescription_id", False))
_VISIT_RECORD = (("id", "pharmacy_visit_records", "record_id", False),)
_REPORT = (("id", "pharmacy_reports", "report_id", False),)
_CARE_PLAN = (("id", "pharmacy_care_plans", "plan_id", False),)
_PRESCRIPTION = (("id", "pharmacy_prescriptions", "prescription_id", False),)
_COUNT_EXCEPTION = (("id", "pharmacy_count_exceptions", "exception_id", False),)
_VISIT = (("visit", "visits", "visit_id", False),)
_VISIT_FACT = _VISIT + (("fact_id", "pharmacy_hearing_facts", "fact_id", False),)
_RECEIPT = (("id", "pharmacy_rx_receipts", "receipt_id", False),)
_DISPENSING_ORDER = (("id", "pharmacy_dispensing_orders", "order_id", False),)
_WORK_ITEM = (("id", "pharmacy_work_items", "work_item_id", False),)
_PAPER_RX = (("prescription", "pharmacy_prescriptions", "prescription_id", False),)


def _write_handover_confirm(db, body, op, ctx):
    return {"record": pharmacy_handover.confirm(db, {
        "patient_id": _id(body.get("patient")), "item_key": _id(body.get("item")),
        "expected_item_version": body.get("expected_item_version"), "result": body.get("result"),
        "actual_quantity": body.get("actual_quantity"), "reason": body.get("reason"),
        "corrects": _optional_id(body.get("corrects"))}, actor=ctx.actor, registry=ctx.registry)}


def _write_delivery_assign(db, body, op, ctx):
    return {"record": pharmacy_deliveries.assign(db, _id(body.get("id")), _id(body.get("visit")),
                                                 expected_version=body.get("expected_version"),
                                                 expected_visit_version=body.get("expected_visit_version"),
                                                 actor=ctx.actor, registry=ctx.registry)}


def _read_residual_handovers(db, params, ctx):
    patient = _id(params.get("patient"))
    return {"patient": patient, "unconfirmed": pharmacy_handover.unconfirmed(db, [patient]),
            "history": pharmacy_handover.history(db, _id(params["item"])) if params.get("item") else []}


def _read_deliveries(db, params, ctx):
    order = _id(params.get("order"))
    return {"order": order, "deliveries": pharmacy_deliveries.of_order(db, order),
            "remainder": pharmacy_deliveries.remainder(db, order),
            "candidates": pharmacy_deliveries.candidates(db, order, today=visits.site_today())}


READS = {
    "change-impact": homecare_registry.read(pharmacy_change_impact.read, subject="patient"),
    "change-reasons": homecare_registry.read(pharmacy_change_reasons.read, subject="patient"),
    "change-worklist": homecare_registry.read(pharmacy_change_worklist.read, subject="office"),
    "residual-handovers": homecare_registry.read(_read_residual_handovers, subject="patient",
        row_refs=(("item", "pharmacy_residual_items", "item_key", True),)),
    "deliveries": homecare_registry.read(_read_deliveries, subject="patient",
        row_refs=(("order", "pharmacy_dispensing_orders", "order_id", False),)),
    "my-interventions": homecare_registry.read(pharmacy_statistics.interventions, subject="office"),
    "hearings": homecare_registry.read(pharmacy_hearings.read, subject="patient"),
    "hearing-reuse": homecare_registry.read(pharmacy_reuse.read, subject="patient"),
    "transcript-usage-context": homecare_registry.read(pharmacy_transcript_clinical.read_usage_context, subject="patient"),
    "transcript-claims": homecare_registry.read(pharmacy_transcript_clinical.read_claim_compare, subject="patient"),
    "transcript-leftover": homecare_registry.read(pharmacy_transcript_clinical.read_leftover_link, subject="patient"),
    "transcript-night-prn": homecare_registry.read(pharmacy_transcript_clinical.read_night_timeline, subject="patient"),
    "transcript-followup": homecare_registry.read(pharmacy_transcript_followup.read, subject="patient"),
    "transcript-candidates": homecare_registry.read(pharmacy_transcript_candidates.read, subject="patient"),
    "intervention-rounds": homecare_registry.read(pharmacy_rounds.read, subject="patient"),
    "hearing-organization": homecare_registry.read(pharmacy_hearing_organize.read, subject="patient"),
    "home-observations": homecare_registry.read(pharmacy_home_observations.read, subject="patient"),
    "life-support": homecare_registry.read(pharmacy_life.read, subject="patient"),
    "life-timeline": homecare_registry.read(pharmacy_life_timeline.read, subject="patient"),
    "onsite-checks": homecare_registry.read(pharmacy_onsite_checks.read, subject="patient"),
    "problem-candidates": homecare_registry.read(pharmacy_problem_candidates.read, subject="patient"),
    "state-review": homecare_registry.read(pharmacy_state_review.read, subject="patient"),
    "wishes": homecare_registry.read(pharmacy_wishes.read, subject="patient"),
    "wish-goals": homecare_registry.read(pharmacy_goals.read, subject="patient"),
    **pharmacy_matching.READS,
    "symptoms": homecare_registry.read(pharmacy_symptoms.read, subject="patient"),
    "discharge": homecare_registry.read(_read_discharge, subject="patient",
        row_refs=(*_PAPER_RX, ("current", "pharmacy_prescriptions", "prescription_id", False))),
    "outcomes": homecare_registry.read(pharmacy_outcomes.read, subject="patient"),
    "problems": homecare_registry.read(problems.list_problems, subject="patient"),
    "problem": homecare_registry.read(problems.detail, subject="patient"),
    "problem-sources": homecare_registry.read(problems.sources, subject="patient"),
    "dispensing.board": homecare_registry.read(dispensing.board, subject="office"),
    "dispensing.order": homecare_registry.read(_read_dispensing_order, subject="patient"),
    "dispensing.by-visits": homecare_registry.read(dispensing.by_visits, subject="office"),
    "facility-rx-calendar": homecare_registry.read(_read_facility_rx_calendar, subject="office"),
    "post-candidates": homecare_registry.read(_read_post_candidates, subject="office"),
    "visit-windows": homecare_registry.read(_read_visit_windows, subject="office"),
    "duration-stats": homecare_registry.read(_read_duration_stats, subject="office"),
    "dose-timing": homecare_registry.read(_read_dose_timing, subject="office"),
    "requirements": homecare_registry.read(_read_requirements, subject="office"),
    "building-candidates": homecare_registry.read(_read_building_candidates, subject="office"),
    "filing": homecare_registry.read(_read_filing, subject="office"),
    "contact-document-draft": homecare_registry.read(_read_contact_document_draft, subject="reference"),
    "joint-multi-confirmations": homecare_registry.read(_read_joint_multi_confirmations, subject="patient"),
    "facility-standards": homecare_registry.read(_read_facility_standards, subject="office"),
    "visit-counts": homecare_registry.read(_read_visit_counts, subject="patient"),
    "coverages": homecare_registry.read(_read_coverages, subject="patient"),
    "coverage-on": homecare_registry.read(_read_coverage_on, subject="patient"),
    "visit-run": homecare_registry.read(visit_run.read, subject="patient"),
    "visit-marks": homecare_registry.read(pharmacy_visit_marks.read, subject="patient"),
    "report-status": homecare_registry.read(pharmacy_report_status.read, subject="office"),
    "visits-missing-marks": homecare_registry.read(pharmacy_visit_marks.missing, subject="patient"),
    "visit-tasks": homecare_registry.read(_read_visit_tasks, subject="patient", row_refs=_VISIT),
    "outstanding-visits": homecare_registry.read(_read_outstanding, subject="office"),
    "care-holds": homecare_registry.read(_read_care_holds, subject="office"),
    "visit-candidates": homecare_registry.read(_read_visit_candidates, subject="patient",
        row_refs=(("prescription_id", "pharmacy_prescriptions", "prescription_id", False),)),
    "holiday-prep": homecare_registry.read(_read_holiday_prep, subject="office"),
    "expected-overdue": homecare_registry.read(_read_expected_overdue, subject="office"),
    "previsit-sheet": homecare_registry.read(_read_previsit_sheet, subject="patient"),
    "expected-next": homecare_registry.read(_read_expected_next, subject="patient"),
    "conversation-marks": homecare_registry.read(_read_conversation_marks, subject="patient"),
    "visit-choices": homecare_registry.read(_read_visit_choices, subject="patient"),
    "visit-records": homecare_registry.read(_read_visit_records, subject="patient"),
    "visit-record-revisions": homecare_registry.read(_read_visit_record_revisions, subject="patient",
        row_refs=_VISIT_RECORD),
    "visit-report-materials": homecare_registry.read(_read_visit_report_materials, subject="patient",
        row_refs=(("record_id", "pharmacy_visit_records", "record_id", False),)),
    "chart-copy": homecare_registry.read(_read_chart_copy, subject="patient", row_refs=_VISIT_RECORD),
    "report-copy": homecare_registry.read(pharmacy_report_copy.read, subject="patient"),
    "reports": homecare_registry.read(_read_reports, subject="patient"),
    "report-document": homecare_registry.read(_read_report_document, subject="patient", row_refs=_REPORT),
    "care-plan-document": homecare_registry.read(_read_care_plan_document, subject="patient"),
    "care-plan-materials": homecare_registry.read(_read_care_plan_materials, subject="patient"),
    "care-plans": homecare_registry.read(_read_care_plans, subject="patient"),
    "care-plan-revisions": homecare_registry.read(_read_care_plan_revisions, subject="patient", row_refs=_CARE_PLAN),
    "care-plan-review": homecare_registry.read(_read_care_plan_review, subject="patient", row_refs=_CARE_PLAN),
    "staff-week-counts": homecare_registry.read(_read_staff_week_counts, subject="office"),
    "count-exceptions": homecare_registry.read(_read_count_exceptions, subject="patient"),
    "period-end": homecare_registry.read(_read_period_end, subject="reference"),
    "missing-starts": homecare_registry.read(_read_missing_starts, subject="office"),
    "pending-periods": homecare_registry.read(_read_pending_periods, subject="office"),
    "usage-review": homecare_registry.read(_read_usage_review, subject="office"),
    "sources": homecare_registry.read(_read_sources, subject="patient"),
    "drug-search": homecare_registry.read(_read_drug_search, subject="reference"),
    "adopted-drugs": homecare_registry.read(_read_adopted_drugs, subject="reference"),
    "checklist": homecare_registry.read(_read_checklist, subject="reference"),
    "usage-presets": homecare_registry.read(_read_usage_presets, subject="reference"),
    "read-mappings": homecare_registry.read(_read_read_mappings, subject="office"),
    "usage-candidates": homecare_registry.read(_read_usage_candidates, subject="patient"),
    "cooperation/enrollment": homecare_registry.read(_read_cooperation_enrollment, subject="patient"),
    "cooperation/enrollments": homecare_registry.read(_read_cooperation_enrollments, subject="office"),
    "cooperation/profile": homecare_registry.read(_read_cooperation_profile, subject="patient"),
    "cooperation/cases": homecare_registry.read(_read_cooperation_cases, subject="office"),
    "cooperation/case": homecare_registry.read(_read_cooperation_case, subject="patient",
        row_refs=(("id", "pharmacy_cooperation_cases", "case_id", False),)),
    "cooperation/events": homecare_registry.read(_read_cooperation_events, subject="patient"),
    "cooperation/events/unlinked": homecare_registry.read(_read_cooperation_events_unlinked, subject="office"),
    "cooperation/contacts": homecare_registry.read(_read_cooperation_contacts, subject="office"),
    "cooperation/incidents": homecare_registry.read(_read_cooperation_incidents, subject="office"),
    "cooperation/amount-suggestion": homecare_registry.read(_read_cooperation_amount_suggestion, subject="reference"),
    "cooperation/settlement": homecare_registry.read(_read_cooperation_settlement, subject="office"),
    "cooperation/performance": homecare_registry.read(_read_cooperation_performance, subject="office"),
    "cooperation/template": homecare_registry.read(_read_cooperation_template, subject="office"),
    "entry-stats": homecare_registry.read(_read_entry_stats, subject="office", actor="required"),
    "prep-changes": homecare_registry.read(_read_prep_changes, subject="patient"),
    "prep-defaults": homecare_registry.read(_read_prep_defaults, subject="patient"),
    "residuals": homecare_registry.read(_read_residuals, subject="patient", row_refs=_VISIT),
    "residual.history": homecare_registry.read(_read_residual_history, subject="patient", row_refs=(_RESIDUAL_REF,)),
    "inquiries": homecare_registry.read(_read_inquiries, subject="patient"),
    "inquiries.of-prescription": homecare_registry.read(_read_rx_inquiries, subject="patient", row_refs=_PAPER_RX),
    "inquiries.timeline": homecare_registry.read(_read_inquiry_timeline, subject="patient"),
    "receipts": homecare_registry.read(_read_receipts, subject="patient"),
    "receipts.of-prescription": homecare_registry.read(_read_rx_receipts, subject="patient", row_refs=_PAPER_RX),
    "receipts.pending": homecare_registry.read(_read_pending_receipts, subject="office"),
    "receipts.entry-backlog": homecare_registry.read(_read_receipt_entry_backlog, subject="office", actor="required"),
    "prescriptions": homecare_registry.read(_read_prescriptions, subject="patient"),
    "dispensing-sources": homecare_registry.read(dispensing_api.read, subject="patient"),
    "prescription-copy": homecare_registry.read(_read_prescription_copy, subject="patient"),
    "drug-timeline": homecare_registry.read(_read_drug_timeline, subject="patient"),
    "drug-timeline.inquiries": homecare_registry.read(_read_drug_timeline_inquiries, subject="patient"),
    "episodes": homecare_registry.read(_read_episodes, subject="patient", row_refs=_VISIT),
    "work-items": homecare_registry.read(_read_work_items, subject="office",
        row_refs=(("episode", "pharmacy_visit_episodes", "episode_id", False),)),
}


def write(db, op, body, *, actor, registry=None, staff_id=None, allowed=None, actor_context=None, care_events=None):
    """POST api/hc/pharmacy/<op>; one registry entry per op (#933)."""
    return homecare_scope.write_module(ROUTES, db, op, body, actor=actor, registry=registry, staff_id=staff_id,
                                       allowed=allowed, actor_context=actor_context, care_events=care_events)


@contextmanager
def _pending_reads(db, op, ctx):
    """Consume a confirmed draft only after the outermost write has committed."""
    ctx.confirmed_reads = set()
    yield
    if op in ("prescription.create", "prescription.reconcile") and not db.in_transaction:
        # Only a new save records verified IDs. Replaying a receipt never consumes a draft.
        for read_id in ctx.confirmed_reads:
            read_session.consume(read_id)


_RECORD_OUTCOME_REFS = (
    ("record_id", "pharmacy_visit_records", "record_id", False),
    ("supersedes", "pharmacy_record_intervention_outcomes", "outcome_id", False),
    ("carryover_id", "visit_carryovers", "carryover_id", False),
    ("use_id", "pharmacy_record_intervention_outcomes", "outcome_id", True),
    ("prescription_id", "pharmacy_prescriptions", "prescription_id", True),
)
_RECORD_ROUND_REFS = (
    ("record", "pharmacy_visit_records", "record_id", False),
    ("supersedes", "pharmacy_record_intervention_rounds", "round_id", False),
)


def _check_episode_body(body, *fields):
    # The domain validates values. Reject workflow instructions beside them before saving any metadata.
    if unknown_fields(body, ("actor", *fields)):
        raise InvalidFields(["values"])


def _write_episode_create(db, body, op, ctx):
    _check_episode_body(body, "values")
    return {"record": episodes.create_episode(db, body.get("values"), actor=ctx.actor)}


def _write_episode_update(db, body, op, ctx):
    _check_episode_body(body, "id", "expected_version", "values")
    return {"record": episodes.update_episode(db, _id(body.get("id")), body.get("values"),
                                              expected_version=body.get("expected_version"), actor=ctx.actor)}


def _write_episode_transition(db, body, op, ctx):
    _check_episode_body(body, "episode_id", "expected_version", "to_phase", "reason")
    return {"record": episodes.transition_episode(db, ctx.registry, _id(body.get("episode_id")), body.get("to_phase"),
                                                  reason=body.get("reason"),
                                                  expected_version=body.get("expected_version"), actor=ctx.actor)}


def _write_work_item_create(db, body, op, ctx):
    _check_episode_body(body, "values")
    return {"record": episodes.create_work_item(db, body.get("values"), actor=ctx.actor)}


def _write_work_item_update(db, body, op, ctx):
    _check_episode_body(body, "id", "expected_version", "values")
    return {"record": episodes.update_work_item(db, _id(body.get("id")), body.get("values"),
                                                expected_version=body.get("expected_version"), actor=ctx.actor)}


def _write_work_item_assign(db, body, op, ctx):
    _check_episode_body(body, "id", "expected_version", "staff_id")
    return {"record": episodes.assign_work_item(db, _id(body.get("id")), body.get("staff_id"),
                                                expected_version=body.get("expected_version"), actor=ctx.actor)}


def _write_work_item_transition(db, body, op, ctx):
    _check_episode_body(body, "id", "expected_version", "to_status", "reason")
    return {"record": episodes.transition_work_item(db, ctx.registry, _id(body.get("id")), body.get("to_status"),
                                                    reason=body.get("reason"),
                                                    expected_version=body.get("expected_version"), actor=ctx.actor)}


# ---- write op handlers: one function per op, gathered in WRITES below (#933) ----

def _write_external_visit_accompany(db, body, op, ctx):
    actor = ctx.actor
    day = body.get("date")
    if not calendar_date(day):
        raise InvalidFields(["date"])
    with transaction(db):
        row = external.get(db, _id(body.get("id")))
        if row["patient_id"] is None or row["kind"] != "house_call":
            raise InvalidFields(["id"])
        patient_id = _id(body["patient"]) if "patient" in body else row["patient_id"]
        if "expected_version" in body and (type(body["expected_version"]) is not int or
                                           row["version"] != body["expected_version"]):
            raise Conflict("version_conflict")
        plan = external.preview(db, row, patient_id, day=day)
        if not plan["days"]:
            raise InvalidFields(["date"])
        if "expected_day" in body and plan["days"][0] != body["expected_day"]:
            raise Conflict("batch_stale")
        created = visits.create_tx(db, ctx.registry, {"patient_id": patient_id, "visit_date": day,
                                                      "kind": "pharmacy.physician_joint",
                                                      "staff_id": body.get("staff_id"),
                                                      "start_time": row["start_time"] or ""}, actor=actor)
        warnings = homecare_schedule.planned_visit_warnings(
            db, ctx.registry, created, position_patient_ids=homecare_links.in_scope_patient_ids(db, ctx.allowed))
    return {"record": created, "warnings": warnings}


def _write_building_confirm(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        requirements.confirm_building_tx(db, _id(body.get("patient_a")), _id(body.get("patient_b")),
                                         body.get("same_building"), body.get("note"), actor=actor,
                                         expected_patient_versions=body.get("expected_patient_versions"),
                                         expected_version=body.get("expected_version"))
    return {"done": True}


def _write_joint_multi_confirm(db, body, op, ctx):
    with transaction(db):
        record = requirements.confirm_joint_multi_tx(
            db, _id(body.get("visit_id")), body.get("values"),
            actor=ctx.actor, expected_version=body.get("expected_version"),
        )
    return {"record": record}


def _clean_transcript_refs(raw):
    if not isinstance(raw, list) or len(raw) > 100:
        raise InvalidFields(["transcript_refs"])
    cleaned = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise InvalidFields(["transcript_refs"])
        field = entry.get("field")
        if not isinstance(field, str) or (field not in records_reports.TEXT_LIMITS and field != "record"):
            raise InvalidFields(["transcript_refs"])
        origin_kind = entry.get("origin_kind", "transcript_direct")
        if origin_kind not in transcript_sources.PROVENANCE_ORIGIN_KINDS:
            raise InvalidFields(["transcript_refs"])
        audio_id = entry.get("audio_id")
        if audio_id is not None and not positive(audio_id):
            raise InvalidFields(["transcript_refs"])
        transcript_version = entry.get("transcript_version")
        if transcript_version is not None and not positive(transcript_version):
            raise InvalidFields(["transcript_refs"])
        segment_n = entry.get("segment_n")
        if segment_n is not None and (type(segment_n) is not int or segment_n < 0):
            raise InvalidFields(["transcript_refs"])
        correction_version = entry.get("correction_version")
        if "correction_version" in entry and (type(correction_version) is not int or correction_version < 0):
            raise InvalidFields(["transcript_refs"])
        span_start = entry.get("span_start")
        span_end = entry.get("span_end")
        if span_start is not None and (type(span_start) is not int or span_start < 0):
            raise InvalidFields(["transcript_refs"])
        if span_end is not None and (type(span_end) is not int or span_end < 0):
            raise InvalidFields(["transcript_refs"])
        excerpt = entry.get("excerpt")
        if excerpt is not None and (not isinstance(excerpt, str) or len(excerpt) > 2000):
            raise InvalidFields(["transcript_refs"])
        cleaned.append({
            "field": field,
            "origin_kind": origin_kind,
            "audio_id": audio_id,
            "transcript_version": transcript_version,
            "segment_n": segment_n,
            "correction_version": correction_version,
            "span_start": span_start,
            "span_end": span_end,
            "excerpt": excerpt,
        })
    return cleaned


def _save_visit_record(db, body, actor, write, *args, **kwargs):
    with transaction(db):
        if "removed_hearing_uses" in body:
            if write is records_reports.create_tx:
                raise InvalidFields(["removed_hearing_uses"])
            kwargs["removed_hearing_uses"] = body["removed_hearing_uses"]
        if "inference_request" in body:
            if write is records_reports.correct_tx:
                raise InvalidFields(["inference_request"])
            kwargs["inference_request"] = body["inference_request"]
        if "transcript_refs" in body:
            kwargs["transcript_refs"] = _clean_transcript_refs(body["transcript_refs"])
        record = write(db, *args, body.get("values"), actor=actor,
                       expected_visit_version=body.get("expected_visit_version"), **kwargs)
        if "choices" in body:
            pharmacy_visit_choices.save_tx(db, record, body["choices"])
        return {"record": record}


def _write_visit_record_create(db, body, op, ctx):
    return _save_visit_record(db, body, ctx.actor, records_reports.create_tx)


def _write_visit_record_update(db, body, op, ctx):
    return _save_visit_record(db, body, ctx.actor, records_reports.update_tx, _id(body.get("id")),
                              expected_version=body.get("expected_version"))


def _write_visit_record_confirm(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        return {"record": records_reports.confirm_tx(db, ctx.registry, _id(body.get("id")),
                                                     expected_version=body.get("expected_version"), actor=actor,
                                                     expected_visit_version=body.get("expected_visit_version"))}


def _write_visit_record_correct(db, body, op, ctx):
    return _save_visit_record(db, body, ctx.actor, records_reports.correct_tx, _id(body.get("id")),
                              reason=body.get("reason") or "", expected_version=body.get("expected_version"))


def _report_visit(body):
    """Keep an omitted visit timestamp distinct from an explicit null throughout report review."""
    return {"expected_visit_version": body.get("expected_visit_version"),
            "expected_visit_created_at": body.get("expected_visit_created_at", records_reports.VISIT_TIME_UNSET)}


def _report_selection(body):
    return {"expected_record_version": body.get("expected_record_version"), **_report_visit(body)}


def _write_visit_report_prepare(db, body, op, ctx):
    require_actor(db, ctx.actor)
    if not isinstance(body.get("key_message", ""), str):
        raise InvalidFields(["key_message"])
    message = {"key_message": body["key_message"]} if "key_message" in body else {}
    return {"record": visit_report_set.prepare(
        db, ctx.registry, _id(body.get("record_id")), actor=ctx.actor, allowed=ctx.allowed,
        recipients=body.get("recipients"), seen_old_reports=body.get("seen_old_reports", ()),
        **_report_selection(body), **message)}


def _write_report_draft(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        return {"record": records_reports.draft_report_tx(
            db, ctx.registry, _id(body.get("record_id")), body.get("recipient_kind"),
            recipient=body.get("recipient", ""), actor=actor, patient_id=body.get("patient_id"),
            expected_report_count=body.get("expected_report_count"), **_report_selection(body))}


def _write_report_confirm(db, body, op, ctx):
    with transaction(db):
        return {"record": records_reports.confirm_report_tx(
            db, ctx.registry, _id(body.get("id")), expected_version=body.get("expected_version"), actor=ctx.actor,
            expected_digest=body.get("expected_digest"), **_report_selection(body))}


def _write_report_provided(db, body, op, ctx):
    with transaction(db):
        return {"record": records_reports.record_provided_tx(
            db, _id(body.get("id")), body.get("values"), expected_version=body.get("expected_version"),
            actor=ctx.actor, **_report_visit(body))}


def _write_care_plan_document_issue(db, body, op, ctx):
    actor = ctx.actor
    # An older preview without a request identity cannot safely be retried.
    if (not body.get("plan_id") or not body.get("expected_digest") or not body.get("expected_check")
            or not body.get("issue_key") or not body.get("expected_actor") or _id(body["expected_actor"]) != actor):
        raise Conflict("version_conflict")
    if type(body.get("draft", False)) is not bool:
        raise ValueError("bad_request")
    return {"document": plan_document.issue(
        db, ctx.registry, _id(body.get("patient")), actor=actor, use_draft=bool(body.get("draft")),
        plan_id=_id(body["plan_id"]) if "plan_id" in body else None, expected_version=body.get("expected_version"),
        expected_digest=body.get("expected_digest"), expected_check=body.get("expected_check"),
        checked=body.get("checked"), issue_key=body.get("issue_key"), allowed=ctx.allowed)}


def _write_care_plan_create(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        return {"record": care_plans.create_tx(db, body.get("values"), actor=actor)}


def _selected_plan(db, body):
    plan_id = _id(body.get("id"))
    if "patient" in body:
        care_plans.versioned(db, plan_id, body.get("expected_version"), patient_id=_id(body["patient"]))
    return plan_id


def _write_care_plan_update(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        return {"record": care_plans.update_tx(db, _selected_plan(db, body), body.get("values"),
                                               expected_version=body.get("expected_version"), actor=actor,
                                               reviewed_fields=body.get("reviewed_fields"))}


def _write_care_plan_confirm(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        return {"record": care_plans.confirm_tx(db, ctx.registry, _selected_plan(db, body),
                                                expected_version=body.get("expected_version"), actor=actor)}


def _write_care_plan_revise(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        return {"record": care_plans.revise_tx(db, _selected_plan(db, body), body.get("values"),
                                               expected_version=body.get("expected_version"), actor=actor,
                                               reviewed_fields=body.get("reviewed_fields") or [])}


def _prescription_result(db, record):
    """Return the same source key as 前回Do without changing the prescription's original link."""
    return {"record": record, "effective_source_id": sources.key_of(db, record)}


def _allergies_review(body):
    return body.get("expected_allergies_digest", prescriptions.UNREVIEWED)


def _create_receipt_link(body):
    """One receipt chosen as the origin of this registration, checked and linked in the same transaction."""
    if "receipt" not in body and "expected_receipt_version" not in body:
        return None
    receipt, version = body.get("receipt"), body.get("expected_receipt_version")
    if not positive(receipt) or not positive(version):
        raise InvalidFields(["receipt"])
    return receipt, version


def _write_prescription_create(db, body, op, ctx):
    """Recheck the caller on every attempt. Never replay a subsequently edited or voided record."""
    if "schedule_preview" in body:
        raise InvalidFields(["schedule_preview"])
    if "mix_recheck" in body:
        raise InvalidFields(["mix_recheck"])  # 照合は保存済みの処方の訂正だけ
    if "reference_ended_on" in body:
        raise InvalidFields(["reference_ended_on"])
    if "residual_course_preview" in body:
        raise InvalidFields(["residual_course_preview"])
    if "rp_split" in body or "rp_split_preview" in body:
        raise InvalidFields(["rp_split"])
    # The stored retry digest must not link a sample to an identified registration.
    body = dict(body)
    sample = body.pop("entry_stats", None)
    if "request_key" not in body:
        # A read can expire before we know whether its registration committed.
        # Only the dated receipt can establish that outcome without a second write.
        values = body.get("values")
        if (body.get("read") is not None or body.get("dispensing_link") is not None
                or registration_evidence.requested(body) or _create_receipt_link(body) is not None
                or isinstance(values, dict) and (values.get("medication_changes") or "regular_copy" in values)):
            raise InvalidFields(["request_key"])
        return _register_prescription(db, body, ctx, sample)
    actor, staff_id = ctx.actor, ctx.staff_id
    if (staff_id is not None and (type(staff_id) is not int or staff_id != actor)
            or "actor" in body and (type(body["actor"]) is not int or body["actor"] != actor)):
        raise ValueError("actor_required")
    with transaction(db):
        medication.check_writer(db, body.get("values"), ctx)
        if body.get("confirm_periods") is True or body.get("dispensing_link") is not None:
            pharmacy_staff.require_pharmacist(db, actor, ctx.registry)
        else:
            require_actor(db, actor)
        answer = homecare_write_requests.once(
            db, "pharmacy/" + op, {**body, "actor": actor},
            lambda clean: _register_prescription(db, clean, ctx, sample), staff_id=staff_id, allowed=ctx.allowed,
            registry=ctx.registry)
        record = answer["record"]
        if not db.execute("SELECT 1 FROM pharmacy_prescriptions WHERE prescription_id=? AND patient_id=? "
                          "AND version=? AND voided_at IS NULL",
                          (record["prescription_id"], record["patient_id"], record["version"])).fetchone():
            raise Conflict("version_conflict")
        if record.get("medication_changes") or "regular_copy" in body["values"]:
            medication.recheck_receipt(db, record, regular="regular_copy" in body["values"])
        dispensing_api.recheck_combined(db, body, answer, ctx)
        # A source merge or undo does not change the prescription's version.
        result = _prescription_result(db, record)
        if "linked_receipt" in answer:
            result["linked_receipt"] = answer["linked_receipt"]
        if "dispensing_source" in answer:
            result["dispensing_source"] = answer["dispensing_source"]
        return result


def _register_prescription(db, body, ctx, sample):
    """A registration; with ``confirm_periods`` a pharmacist's registration and confirmation in one transaction.

    The confirmation is refused as a whole (pharmacist_required, a missing start): no registration is left behind.
    Only a new registration takes it; an edit keeps the two steps (owner decision 2 of design v4)."""
    confirm = body.get("confirm_periods", False)
    if type(confirm) is not bool:
        raise InvalidFields(["confirm_periods"])
    with transaction(db):
        # お薬手帳のコードからの登録（#1429）は、撮った時の条件をこの取引の中で確かめ直す。
        read = _verified_read(db, body, body.get("values"), ctx)
        expected_digest = body.get("expected_digest", prescriptions.UNREVIEWED)
        evidence, evidenced = None, registration_evidence.requested(body)
        if body.get("dispensing_link") is not None or evidenced:
            values = body.get("values")
            docs = (read_matches.documents_for(db, values["patient_id"], (read,), actor=ctx.actor, allowed=ctx.allowed)
                    if read and isinstance(values, dict) and values.get("patient_id") else ())
            draft = prescriptions.draft(db, values,
                                        registration_choice=body.get("registration_choice", registration.OMITTED),
                                        expected_source_version=body.get("expected_source_version"),
                                        expected_previous_key=body.get("expected_previous_key"),
                                        read=read, documents=docs)
            registration_evidence.check_recovery(body, draft)
            combined = dispensing_api.review_combined(db, body, draft, read, ctx, saving=True,
                                                      verify_digest=not evidenced)
            if evidenced:
                digest, evidence, _ = registration_evidence.review(
                    db, body, draft, read, ctx, base=combined["digest"] if combined else draft["digest"])
                if digest != body.get("expected_digest"):
                    raise InvalidFields(["expected_digest"])
            expected_digest = draft["digest"]
        record = prescriptions.create_tx(db, body.get("values"), actor=ctx.actor,
                                         registration_choice=body.get("registration_choice", registration.OMITTED),
                                         expected_digest=expected_digest,
                                         expected_source_version=body.get("expected_source_version"),
                                         expected_previous_key=body.get("expected_previous_key"),
                                         expected_allergies_digest=_allergies_review(body),
                                         expected_patient_version=body.get("expected_patient_version"), read=read,
                                         evidence=evidence)
        linked_receipt = None
        if link := _create_receipt_link(body):
            receipt, receipt_version = link
            linked_receipt = receipts.link_tx(db, receipt, record["prescription_id"], expected_version=receipt_version,
                                              actor=ctx.actor, preserve_reception=True)
            record = prescriptions.prescription(db, record["prescription_id"])
        if read and read["remember"]:
            read_mappings.remember_many_tx(db, read["remember"], actor=ctx.actor)
        if confirm:
            record = prescriptions.confirm_periods_tx(db, record["prescription_id"], expected_version=record["version"],
                                                      actor=ctx.actor, registry=ctx.registry, ctx=ctx)
        pharmacy_prep.reason_tx(db, record, body, ctx.actor)
        dispensing.from_registration_tx(db, record, ctx.actor)
        linked_source = dispensing_api.link_combined_tx(db, body, record, read, ctx)
        pharmacy_entry_stats.count_tx(db, sample)
        if read is not None:
            ctx.confirmed_reads.add(read["id"])
        result = _prescription_result(db, record)
        if linked_receipt is not None:
            result["linked_receipt"] = {key: linked_receipt[key] for key in
                                        ("receipt_id", "patient_id", "prescription_id", "version", "received_at")}
        if linked_source is not None:
            result["dispensing_source"] = linked_source
        return result


def _use_dispensed_on(body):
    """同日ボタンの操作だけを受け取る。交付日の由来は原本と入力からサーバーが決める。"""
    same = body.get("use_dispensed_on", False)
    if "issued_on_basis" in body or type(same) is not bool or same and body.get("read") is None:
        raise InvalidFields(["issued_on"])
    return same


def _verified_read(db, body, values, ctx):
    same = _use_dispensed_on(body)
    read = body.get("read")
    if read is None:
        return None
    if "prep_default" in body:
        raise InvalidFields(["prep_default"])
    verified = read_session.verify(db, ctx.registry, read, values, staff_id=ctx.staff_id, allowed=ctx.allowed)
    return {**verified, "use_dispensed_on": same}


def _mix_recheck(body):
    """キーがあるときだけ渡す。明示の null は「指定なし」にせず、照合側で拒否する。"""
    return {"mix_recheck": body["mix_recheck"]} if "mix_recheck" in body else {}


def _write_prescription_preview(db, body, op, ctx):
    """The outlook of a draft being entered (design 3.15): its lines as a save would write them, the expected next
    date after its own lines and the difference from the partner a save would be compared with. Nothing is saved."""
    edited = body.get("id")
    prescription_id = None if edited in (None, "") else _id(edited)
    homecare_links.require_row_patient_scope(db, "pharmacy_prescriptions", "prescription_id", prescription_id, ctx.allowed)
    if "reference_ended_on" in body and (
            body.get("regular_starts") is not True or prescription_id is not None or "rp_split_preview" in body
            or not calendar_date(body["reference_ended_on"])):
        raise InvalidFields(["reference_ended_on"])
    if "packet_references" in body and (
            body["packet_references"] is not True or body.get("entry_summary") is not True
            or "rp_split_preview" in body or "review_carryover" in body):
        raise InvalidFields(["packet_references"])
    if "prep_default" in body and (prescription_id is not None or "rp_split_preview" in body or "review_carryover" in body):
        raise InvalidFields(["prep_default"])
    if "mix_recheck" in body and ("rp_split_preview" in body or "review_carryover" in body):
        raise InvalidFields(["mix_recheck"])
    if "residual_course_preview" in body or "rp_split_preview" in body:
        with nullcontext() if db.in_transaction else read_snapshot(db):
            if "residual_course_preview" in body:
                return {"residual_course": split_review.course_preview(db, prescription_id, body, ctx)}
            return {"rp_split": split_review.preview(db, prescription_id, body, ctx)}
    if "rp_split" in body and (prescription_id is None or "review_carryover" in body):
        raise InvalidFields(["rp_split"])
    if "review_carryover" in body:
        if body["review_carryover"] is not True or prescription_id is None or "values" in body:
            raise InvalidFields(["review_carryover"])
        return {"carryover_review": prescriptions.preview_period_review(
            db, prescription_id, ctx=ctx, expected_allergies_digest=_allergies_review(body), **_prescription_review(body))}
    values = body.get("values")
    medication.check_writer(db, values, ctx, preview=True)
    if isinstance(values, dict) and ctx.allowed is not None:
        homecare_links.require_patient_scope(db, values.get("patient_id"), ctx.allowed)
        homecare_links.require_row_patient_scope(db, "pharmacy_prescriptions", "prescription_id",
                                                values.get("copied_from"), ctx.allowed)
    if body.get("read") is not None and prescription_id is not None:
        raise InvalidFields(["read"])
    if body.get("dispensing_link") is not None and prescription_id is not None:
        raise InvalidFields(["dispensing_link"])
    if "carryover" in body and prescription_id is not None:
        raise InvalidFields(["carryover"])
    read = _verified_read(db, body, values, ctx)
    documents = (read_matches.documents_for(db, values["patient_id"], (read,), actor=ctx.actor, allowed=ctx.allowed)
                 if read else ())
    draft = prescriptions.draft(db, values, prescription_id=prescription_id, ctx=ctx,
                                registration_choice=body.get("registration_choice", registration.OMITTED),
                                expected_version=body.get("expected_version", prescriptions.UNREVIEWED),
                                expected_source_version=body.get("expected_source_version"),
                                expected_previous_key=body.get("expected_previous_key"), read=read, documents=documents,
                                include_instruction_numbers=body.get("entry_summary") is True,
                                **_mix_recheck(body))
    if "rp_split" in body:
        split_review.review(db, draft, body.get("expected_version"), body["rp_split"], ctx, onetime=body.get("onetime"))
    registration_evidence.check_recovery(body, draft)
    combined = dispensing_api.review_combined(db, body, draft, read, ctx, saving=False)
    selection = draft["selection"]
    previous = selection["previous"]
    shown = read_matches.display(draft) if "matches" in draft else {}
    for field in ("registration", "instructions", "mix_recheck", *medication.INPUTS):
        if field in draft:
            shown[field] = draft[field]
    if "instruction_comparison" in selection:
        shown["instruction_comparison"] = selection["instruction_comparison"]
    if read is not None:
        shown.update(duplicate=draft["duplicate"], remember=read_mappings.upcoming(db, read["remember"]))
    if "paper_origin" in draft:
        shown["paper_origin"] = draft["paper_origin"]
    if prescription_id is not None:
        dispensing_api.attach_correction_reviews(db, draft, ctx)
        shown.update({key: draft[key] for key in ("period_confirmation_kept", "carryover_invalidated")})
    if "three_layer" in draft:
        shown["three_layer"] = draft["three_layer"]
    if combined is not None:
        review = shown["dispensing_link"] = combined["dispensing_link"]
        shown["three_layer"] = paper_lifecycle.three_layer_view(
            draft.get("paper_origin"), draft, review["source"], review=review, creating=True)
    if "regular_starts" in body:
        if body["regular_starts"] is not True or prescription_id is not None:
            raise InvalidFields(["regular_starts"])
    if "regular_references" in body:
        shown["regular_references"] = pharmacy_medication_review.preview_references(db, draft, body["regular_references"])
    if ref := copying.medication_previous(db, draft):
        shown["medication_previous"] = ref
    digest = combined["digest"] if combined is not None else draft["digest"]
    evidence = {}
    if registration_evidence.requested(body) and digest is not None:
        digest, evidence, evidence_shown = registration_evidence.review(db, body, draft, read, ctx, base=digest)
        shown.update(evidence_shown)
    elif combined is not None and digest is None:
        shown.update(registration_evidence.unpaired_offers(db, body, draft, read, ctx))
    if "regular_starts" in body:
        shown["regular_starts"] = carryover_registration.start_preview(
            db, body, draft, ctx, read=read, offer=shown.get("read_carryover"))
        if "reference_ended_on" in body:
            manual = shown["regular_starts"].get("unconfirmed")
            if not manual or not manual["eligible_rps"] or manual["reference_previous_ended_on"] != body["reference_ended_on"]:
                raise InvalidFields(["reference_ended_on"])
    if "next_regular_outlook" in body:
        if body["next_regular_outlook"] is not True:
            raise InvalidFields(["next_regular_outlook"])
        import pharmacy_next_regular_preview
        shown["next_regular_outlook"] = pharmacy_next_regular_preview.preview(
            db, body, draft, shown, ctx, carryover=evidence.get("carryover"))
    shown.update(registration_evidence.proposals(db, draft))
    if "schedule_preview" in body:
        import pharmacy_schedule_proposal
        shown["schedule_preview"] = pharmacy_schedule_proposal.preview(db, draft, body["schedule_preview"], ctx)
    if "entry_summary" in body:
        if body["entry_summary"] is not True:
            raise InvalidFields(["entry_summary"])
        unpaired = (registration_evidence.unpaired_periods(db, body, draft, read, ctx)
                    if combined is not None and digest is None else {})
        shown["entry_summary"] = entry_preview.summarize(draft, shown, unpaired=unpaired)
        if body.get("packet_references"):
            import pharmacy_entry_packets
            pharmacy_entry_packets.attach(db, ctx, draft, shown["entry_summary"])
        standalone = selection.get("standalone_preparation_comparison")
        if standalone and (standalone["items"] or standalone["unavailable_collections"]):
            shown["standalone_preparation_comparison"] = standalone
    return {**shown, "lines": draft["lines"], "prep_groups": draft["prep_groups"], "mixes": draft["mixes"],
            "header": {field: draft[field] for field in (*prescriptions.HEADER_FIELDS, "issued_on_basis")
                       if field in draft}, "digest": digest,
            "rp_numbers": draft["rp_numbers"], "unverified_products": draft["unverified_products"],
            "expected_next": None if draft["prescription_kind"] == "temporary"
            else pharmacy_expected.expected_after(draft["lines"], draft["issued_on"], instructions=draft.get("instructions")),
            "comparison_state": selection["state"], "unchosen": selection["unchosen"],
            "previous": copying.reference(previous),
            "previous_period_confirmed": (previous.get("period_confirmed_by") is not None) if previous else None,
            "line_pairs": [[old, new] for old, new in sorted(selection["line_pairs"].items())] if "line_pairs" in selection else [],
            "differences": selection["differences"], "marks": selection["marks"]}


def _prescription_review(body):
    """Older clients supply only the prescription version."""
    return {"expected_version": body.get("expected_version"),
            "expected_patient_id": body.get("expected_patient_id"),
            "expected_patient_version": body.get("expected_patient_version")}


def _write_prescription_update(db, body, op, ctx):
    if "reference_ended_on" in body:
        raise InvalidFields(["reference_ended_on"])
    if "schedule_preview" in body:
        raise InvalidFields(["schedule_preview"])
    if "residual_course_preview" in body:
        raise InvalidFields(["residual_course_preview"])
    if "rp_split_preview" in body:
        raise InvalidFields(["rp_split_preview"])
    if "registration_choice" in body:
        raise InvalidFields(["registration_choice"])
    if body.get("dispensing_link") is not None:
        raise InvalidFields(["dispensing_link"])
    if "carryover" in body:
        raise InvalidFields(["carryover"])  # 引継ぎは新しい登録だけに付く
    if "read" in body:
        raise InvalidFields(["read"])  # 読み取りは新しい登録だけに付く
    _use_dispensed_on(body)
    with transaction(db):
        medication.check_writer(db, body.get("values"), ctx)
        before = prescriptions.prescription(db, _id(body.get("id")))
        record = prescriptions.update_tx(db, before["prescription_id"], body.get("values"), ctx=ctx,
                                         expected_digest=body.get("expected_digest", prescriptions.UNREVIEWED),
                                         evidence=registration_evidence.columns(body),
                                         rp_split=body.get("rp_split", prescriptions.UNREVIEWED),
                                         **_mix_recheck(body),
                                         expected_allergies_digest=_allergies_review(body),
                                         actor=ctx.actor, **_prescription_review(body))
        pharmacy_prep.reason_tx(db, record, body, ctx.actor, before)
        return _prescription_result(db, record)


def _write_prescription_void(db, body, op, ctx):
    target = body.get("superseded_by")
    return {"record": prescriptions.void(db, _id(body.get("id")), body.get("kind"), body.get("note", ""),
                                         superseded_by=None if target in (None, "") else _id(target),
                                         actor=ctx.actor, **_prescription_review(body))}


def _write_care_review(db, body, op, ctx):
    return {"record": care_reviews.record(db, _id(body.get("patient")), body.get("values"),
                                          expected_revision=body.get("expected_revision"), actor=ctx.actor)}


def _write_visit_tasks(db, body, op, ctx):
    return {"record": visit_tasks.save(db, _id(body.get("id")), body.get("values"), actor=ctx.actor,
                                       expected_version=body.get("expected_version"),
                                       expected_review=body.get("expected_review"))}


def _write_coverage_create(db, body, op, ctx):
    actor = ctx.actor
    return {"record": coverages.create(db, body.get("values"), actor=actor)}


def _write_count_exception_create(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        exception_id = count_exceptions.create_tx(db, _id(body.get("patient")), body.get("values"), actor=actor)
    return {"record": {"exception_id": exception_id}}


def _write_count_exception_update(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        count_exceptions.update_tx(db, _id(body.get("id")), body.get("values"),
                                   expected_version=body.get("expected_version"), actor=actor)
    return {"record": {"exception_id": _id(body.get("id"))}}


def _write_count_exception_end(db, body, op, ctx):
    actor = ctx.actor
    with transaction(db):
        count_exceptions.end_tx(db, _id(body.get("id")), body.get("ended_on"),
                                expected_version=body.get("expected_version"), actor=actor)
    return {"record": {"exception_id": _id(body.get("id"))}}


def _write_coverage_update(db, body, op, ctx):
    actor = ctx.actor
    return {"record": coverages.update(db, _id(body.get("id")), body.get("values"),
                                       expected_version=body.get("expected_version"), actor=actor)}


def _write_prescription_copy_text(db, body, op, ctx):
    # Patient data leaving the ledger only ever follows the operator's own review of what will
    # leave: the digest of that review is required input here, never optional (#931).
    if body.get("expected_digest") in (None, ""):
        raise InvalidFields(["expected_digest"])
    return {"record": copying.copy_text(db, *_copy_selection(body), actor=ctx.actor,
                                        expected_digest=body.get("expected_digest"))}


def _chart_review(body):
    """写しの文を出す・印を付ける操作は、人が確認した文の digest を必ず受け取る（#931 と同じ決まり）。"""
    if not isinstance(body.get("expected_digest"), str) or not body["expected_digest"]:
        raise InvalidFields(["expected_digest"])
    return body["expected_digest"]


def _write_chart_copy_text(db, body, op, ctx):
    with transaction(db):
        return {"record": chart_copy.copy_text_tx(db, _id(body.get("id")), expected_version=body.get("expected_version"),
                                                  expected_digest=_chart_review(body), actor=ctx.actor)}


def _write_chart_copy_mark(db, body, op, ctx):
    with transaction(db):
        return {"record": chart_copy.mark_tx(db, _id(body.get("id")), expected_version=body.get("expected_version"),
                                             expected_digest=_chart_review(body), actor=ctx.actor)}


def _write_chart_copy_reverse(db, body, op, ctx):
    with transaction(db):
        return {"record": chart_copy.reverse_tx(db, _id(body.get("id")), actor=ctx.actor)}


def _write_prescription_confirm_periods(db, body, op, ctx):
    digest = body.get("carryover_review_digest")
    if "carryover_review_digest" in body and (not isinstance(digest, str) or not digest):
        raise InvalidFields(["carryover_review_digest"])
    return {"record": prescriptions.confirm_periods(db, _id(body.get("id")),
                                                    carryover_review_digest=digest,
                                                    expected_allergies_digest=_allergies_review(body),
                                                    actor=ctx.actor, registry=ctx.registry, ctx=ctx,
                                                    **_prescription_review(body))}


def _write_residual_use(db, body, op, ctx):
    with transaction(db):
        return residuals.use_tx(db, op, body, actor=ctx.actor, registry=ctx.registry)


def _write_residual(db, body, op, ctx):
    with transaction(db):
        return {"record": residuals.write_tx(db, op, body, actor=ctx.actor)}


def _write_inquiry(db, body, op, ctx):
    # 伝えた相手を選んだときは、連絡の記録も同じ transaction で1件残す（#655）。照会の状態には影響しない。
    contact = body.get("contact") if op == "inquiry.send" else None
    fields = {key: value for key, value in body.items() if key != "contact" or op != "inquiry.send"}
    with transaction(db):
        if op == "inquiry.answer" and "reply_evidence" in fields:
            fields = pharmacy_matching.verified_answer(db, fields, ctx)
        record = inquiries.write_tx(db, op, fields, actor=ctx.actor, registry=ctx.registry)
        if contact is not None:
            if not isinstance(contact, dict) or contact.keys() != {"recipient_kind", "recipient_id"}:
                raise InvalidFields(["contact"])
            try:
                homecare_contacts.record_tx(db, ctx.registry, record["patient_id"], {
                    **contact, "purpose": "pharmacy.proposal", "channel": record["channel"], "direction": "out",
                    "result": "waiting", "contacted_at": record["sent_at"], "visit_id": record["visit_id"]},
                    inquiry=homecare_contacts.inquiry_reference(
                        "pharmacy", record["kind"], record["inquiry_id"], record["version"]), actor=ctx.actor)
            except InvalidFields as exc:  # 連絡した日時は、照会の入力欄では実施日時
                raise InvalidFields(["sent_at" if name == "contacted_at" else name for name in exc.fields]) from exc
        elif op == "inquiry.answer":
            reference = homecare_contacts.open_inquiry_reference(
                db, record["patient_id"], homecare_contacts.inquiry_reference(
                    "pharmacy", record["kind"], record["inquiry_id"], fields["expected_version"]))
            homecare_contacts.record_reply_tx(db, record["patient_id"], reference, record["answered_at"], actor=ctx.actor)
        elif op == "inquiry.withdraw":
            reference = homecare_contacts.open_inquiry_reference(
                db, record["patient_id"], homecare_contacts.inquiry_reference(
                    "pharmacy", record["kind"], record["inquiry_id"], fields["expected_version"]))
            homecare_contacts.end_inquiry_tx(db, record["patient_id"], reference, actor=ctx.actor)
        return {"record": record}


def _write_receipt(db, body, op, ctx):
    fields = ("values",) if op == "receipt.record" else (
        "id", "expected_version", "prescription" if op == "receipt.link" else "reason")
    if op == "receipt.instruction":
        fields = (*fields, "residual_instruction")
    if unknown_fields(body, ("actor", *fields)):
        raise InvalidFields(["values"])
    with transaction(db):
        if op == "receipt.record":
            return {"record": receipts.record_tx(db, body.get("values"), actor=ctx.actor)}
        if op == "receipt.link":
            return {"record": receipts.link_tx(db, body.get("id"), body.get("prescription"),
                                               expected_version=body.get("expected_version"), actor=ctx.actor)}
        return {"record": receipts.change_tx(db, op, body, actor=ctx.actor)}


def _write_supply_adjust(db, body, op, ctx):
    if type(body.get("expected_basis_version")) is not int:
        raise InvalidFields(["expected_basis_version"])
    return {"record": pharmacy_supply.adjust(db, {"patient_id": _id(body.get("patient")),
                                                  "kind": body.get("kind"), "adjusted_on": body.get("date"),
                                                  "reason": body.get("reason"),
                                                  "basis_prescription_id": _id(body.get("basis_prescription")),
                                                  "observation_id": _optional_id(body.get("observation"))},
                                             actor=ctx.actor, registry=ctx.registry,
                                             expected_basis_version=body["expected_basis_version"],
                                             expected_observation_version=body.get("expected_observation_version"))}


def _write_delivery_create(db, body, op, ctx):
    lines = body.get("lines")
    return {"record": pharmacy_deliveries.create(db, {
        "patient_id": _id(body.get("patient")), "order_id": _id(body.get("order")), "kind": body.get("kind"),
        "lines": lines, "expected_order_version": body.get("expected_order_version"),
        "visit_id": _optional_id(body.get("visit")), "planned_on": body.get("planned_on"),
        "time_band": body.get("time_band"), "method": body.get("method"), "assignee": _optional_id(body.get("assignee")),
        "redelivers": _optional_id(body.get("redelivers"))}, actor=ctx.actor, registry=ctx.registry)}


def _write_delivery_advance(db, body, op, ctx):
    return {"record": pharmacy_deliveries.advance(db, _id(body.get("id")), {
        "expected_version": body.get("expected_version"), "state": body.get("state"),
        "recipient_kind": body.get("recipient_kind"), "recipient_name": body.get("recipient_name"),
        "recipient_note": body.get("recipient_note"), "method": body.get("method"),
        "failure_reason": body.get("failure_reason")}, actor=ctx.actor, registry=ctx.registry)}


def _write_supply_observation(db, body, op, ctx):
    return {"record": supply_observations.save(db, body, actor=ctx.actor, registry=ctx.registry)}


def _write_supply_clear(db, body, op, ctx):
    return {"record": pharmacy_supply.clear(db, _id(body.get("id")), expected_version=body.get("expected_version"),
                                            actor=ctx.actor, registry=ctx.registry)}


def _write_source_merge(db, body, op, ctx):
    actor = ctx.actor
    return {"record": sources.merge(db, _id(body.get("from")), _id(body.get("into")), body.get("note", ""),
                                    expected_version=body.get("expected_version"), actor=actor)}


def _write_source_unmerge(db, body, op, ctx):
    actor = ctx.actor
    return {"record": sources.unmerge(db, _id(body.get("id")), body.get("note", ""),
                                      expected_version=body.get("expected_version"), actor=actor)}


def _write_source_backfill(db, body, op, ctx):
    actor = ctx.actor
    return {"record": sources.backfill(db, actor=actor)}


def _write_adopted_drug_add(db, body, op, ctx):
    if "expected_product" in body and not isinstance(body["expected_product"], dict):
        raise InvalidFields(["expected_product"])
    readoption = None
    if "id" in body or "expected_version" in body:
        readoption = (body.get("id"), body.get("expected_version"))
    return {"record": adopted.add(db, drug_search.config(), body.get("code"), actor=ctx.actor,
                                  expected_product=body.get("expected_product"), readoption=readoption)}


def _write_adopted_drug_remove(db, body, op, ctx):
    return {"record": adopted.remove(db, _id(body.get("id")), expected_version=body.get("expected_version"),
                                     actor=ctx.actor)}


def _adopted_drug_preview(db, body, op, ctx):
    """What an import of the CSV lines would adopt; nothing is saved (the import repeats the check)."""
    return adopted.preview(drug_search.config(), body.get("lines"))


def _write_adopted_drug_import(db, body, op, ctx):
    return {"record": adopted.import_codes(db, drug_search.config(), body.get("codes"), body.get("digest"),
                                           actor=ctx.actor)}


def _write_prescription_scan(db, body, op, ctx):
    """写真の経路（local_chat_pharmacy_read）だけが呼ぶ。読んだコードの片を足し、そろえば初期値を返す。"""
    return read_session.scan(db, ctx.registry, body, actor=ctx.actor, staff_id=ctx.staff_id, allowed=ctx.allowed)


def _write_prescription_scan_start(db, body, op, ctx):
    return read_session.start(db, ctx.registry, body, staff_id=ctx.staff_id, allowed=ctx.allowed)


def _write_prescription_scan_discard(db, body, op, ctx):
    return read_session.discard(body, staff_id=ctx.staff_id)


def _write_read_mapping_remove(db, body, op, ctx):
    return {"record": read_mappings.remove(db, _id(body.get("id")), expected_version=body.get("expected_version"),
                                           actor=ctx.actor)}


def _usage_preset_values(body):
    return {key: value for key, value in body.items() if key not in ("actor", "id", "expected_version")}


def _write_usage_preset_create(db, body, op, ctx):
    return {"record": usage_presets.create(db, _usage_preset_values(body), actor=ctx.actor)}


def _write_usage_preset_update(db, body, op, ctx):
    return {"record": usage_presets.update(db, _id(body.get("id")), _usage_preset_values(body),
                                           expected_version=body.get("expected_version"), actor=ctx.actor)}


def _write_usage_preset_remove(db, body, op, ctx):
    return {"record": usage_presets.remove(db, _id(body.get("id")), expected_version=body.get("expected_version"),
                                           actor=ctx.actor)}


def _write_usage_preset_restore(db, body, op, ctx):
    return {"record": usage_presets.restore(db, _id(body.get("id")), expected_version=body.get("expected_version"),
                                            actor=ctx.actor)}


def _write_usage_preset_reorder(db, body, op, ctx):
    patients = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    return {"record": usage_presets.reorder(db, body.get("ids"), body.get("digest"), actor=ctx.actor,
                                             patients=patients)}


def _usage_preset_preview(db, body, op, ctx):
    """What an import of the CSV lines would write; nothing is saved (the import repeats the check)."""
    return usage_presets.preview(db, body.get("lines"))


def _write_usage_preset_import(db, body, op, ctx):
    return {"record": usage_presets.import_rows(db, body.get("rows"), body.get("digest"), actor=ctx.actor)}


def _write_prescription_restore(db, body, op, ctx):
    return {"record": prescriptions.restore(db, _id(body.get("id")), body.get("note", ""),
                                            actor=ctx.actor, **_prescription_review(body))}


def _write_cooperation_enrollment_save(db, body, op, ctx):
    return {"record": cooperation.save_enrollment(db, body.get("values"), actor=ctx.actor,
                                                  expected_version=body.get("expected_version"))}


def _write_cooperation_profile_save(db, body, op, ctx):
    return {"record": cooperation.save_profile(db, body.get("values"), actor=ctx.actor,
                                               expected_version=body.get("expected_version"))}


def _write_cooperation_profile_apply_patient(db, body, op, ctx):
    return {"record": cooperation.apply_profile_to_patient(
        db, _id(body.get("patient")), expected_version=body.get("expected_version"),
        expected_profile_version=body.get("expected_profile_version"), actor=ctx.actor)}


def _write_cooperation_case_create(db, body, op, ctx):
    return {"record": cooperation.create_case(db, body.get("values"), actor=ctx.actor)}


def _write_cooperation_case_update(db, body, op, ctx):
    return {"record": cooperation.update_case(db, _id(body.get("id")), body.get("values"),
                                              expected_version=body.get("expected_version"), actor=ctx.actor)}


def _write_cooperation_contact_create(db, body, op, ctx):
    return {"record": cooperation.save_contact(db, body.get("values"), actor=ctx.actor)}


def _write_cooperation_contact_update(db, body, op, ctx):
    return {"record": cooperation.save_contact(db, body.get("values"), actor=ctx.actor,
                                               expected_version=body.get("expected_version"),
                                               contact_id=_id(body.get("id")))}


def _write_cooperation_incident_create(db, body, op, ctx):
    return {"record": cooperation.save_incident(db, body.get("values"), actor=ctx.actor)}


def _write_cooperation_incident_update(db, body, op, ctx):
    _require_incident_patient(db, _id(body.get("id")), ctx.allowed)
    return {"record": cooperation.save_incident(db, body.get("values"), actor=ctx.actor,
                                                expected_version=body.get("expected_version"),
                                                incident_id=_id(body.get("id")))}


def _write_drug_timeline_print(db, body, op, ctx):
    return drug_timeline.print_sheet(db, _id(body.get("patient")), start=body.get("from"), end=body.get("to"),
                                     expected_revision=body.get("expected_revision"), actor=ctx.actor)


def _write_drug_link_create(db, body, op, ctx):
    return {"record": drug_links.create(db, {"patient_id": _id(body.get("patient")), "a": body.get("a"),
                                             "b": body.get("b"), "a_members": body.get("a_members"),
                                             "b_members": body.get("b_members")},
                                        actor=ctx.actor, registry=ctx.registry)}


def _write_drug_link_remove(db, body, op, ctx):
    return {"record": drug_links.remove(db, _id(body.get("id")), body.get("expected_version"),
                                        actor=ctx.actor, registry=ctx.registry)}


_CAUSE_FIELDS = ("prescription_id", "expected_prescription_version", "visit_id", "inquiry_id",
                 "expected_target_version")


def _write_change_cause_create(db, body, op, ctx):
    with transaction(db):
        return {"record": change_causes.create_tx(db, {key: body.get(key) for key in _CAUSE_FIELDS},
                                                  actor=ctx.actor, registry=ctx.registry)}


def _write_change_cause_remove(db, body, op, ctx):
    with transaction(db):
        return {"record": change_causes.remove_tx(db, _id(body.get("id")), body.get("expected_version"),
                                                  actor=ctx.actor, registry=ctx.registry)}


# 文書の作り手（文書基盤 B02）。種別と表示名は pharmacy_module の documents・drafters に宣言する。
DRAFTERS = {visit_report.KIND: visit_report.DRAFTER}
DOCUMENT_CHECKS = pharmacy_report_shorten.DOCUMENT_CHECKS
DOCUMENT_REVIEWS = {visit_report.KIND: pharmacy_report_review.inputs}


WRITES = {
    "post-candidate.record": homecare_registry.write(_write_post_candidate_record, level="clinical_draft"),
    "post-candidate.decide": homecare_registry.write(_write_post_candidate_decide, level="clinical_confirm"),
    "goal.record": homecare_registry.write(pharmacy_goals.write, level="clinical_confirm",
        row_refs=(("supersedes", "pharmacy_wish_goals", "goal_id", False),
                  ("wish_id", "pharmacy_wishes", "wish_id", True),
                  ("problem_id", "pharmacy_problems", "problem_id", True),
                  ("use_id", "pharmacy_intervention_outcomes", "outcome_id", True))),
    "goal.report": homecare_registry.write(pharmacy_goals.write, level="clinical_confirm",
        row_refs=(("goal_id", "pharmacy_wish_goals", "goal_id", False),)),
    "problem.decide": homecare_registry.write(pharmacy_problem_candidates.write, level="clinical_confirm",
        row_refs=(("problem", "pharmacy_problems", "problem_id", False),)),
    "round.record": homecare_registry.write(pharmacy_rounds.write, level="clinical_confirm",
        row_refs=(("inquiry", "pharmacy_inquiries", "inquiry_id", False),
                  ("supersedes", "pharmacy_intervention_rounds", "round_id", False)),
        alternate=("record", _RECORD_ROUND_REFS)),
    "change-reason.create": homecare_registry.write(pharmacy_change_reasons.write, level="clinical_confirm",
        row_refs=(("prescription_id", "pharmacy_prescriptions", "prescription_id", False),
                  ("previous_id", "pharmacy_prescriptions", "prescription_id", False),
                  ("cause_id", "pharmacy_change_causes", "cause_id", False))),
    "change-reason.remove": homecare_registry.write(pharmacy_change_reasons.write, level="clinical_confirm",
        row_refs=(("id", "pharmacy_change_reasons", "reason_id", False),)),
    "life-rule.save": homecare_registry.write(pharmacy_life.write, level="nonclinical_write", dated_request_key=True,
        row_refs=(("supersedes", "pharmacy_life_rules", "rule_id", False),)),
    "life-event.save": homecare_registry.write(pharmacy_life_timeline.write, level="nonclinical_write", dated_request_key=True,
        row_refs=(("supersedes", "pharmacy_life_events", "event_id", False),
                  ("prescription_id", "pharmacy_prescriptions", "prescription_id", True),
                  ("rule_id", "pharmacy_life_rules", "rule_id", True),
                  ("outcome_id", "pharmacy_intervention_outcomes", "outcome_id", True))),
    "life-exception.save": homecare_registry.write(pharmacy_life.write, level="nonclinical_write", dated_request_key=True,
        row_refs=(("supersedes", "pharmacy_life_exceptions", "exception_id", False),
                  ("rule_id", "pharmacy_life_rules", "rule_id", True))),
    **{"state." + action: homecare_registry.write(pharmacy_state_review.write, level="clinical_confirm")
       for action in ("confirm", "baseline", "review", "resolve")},
    "onsite.save": homecare_registry.write(pharmacy_onsite_checks.write, level="clinical_confirm", dated_request_key=True,
        row_refs=_VISIT),
    "wish.record": homecare_registry.write(pharmacy_wishes.write, level="clinical_confirm",
        row_refs=(("supersedes", "pharmacy_wishes", "wish_id", False),
                  ("fact_id", "pharmacy_hearing_facts", "fact_id", True))),
    "hearing.save": homecare_registry.write(pharmacy_hearings.write, level="clinical_draft", row_refs=_VISIT),
    "hearing.withdraw": homecare_registry.write(pharmacy_hearings.write, level="clinical_draft",
        row_refs=(("visit", "visits", "visit_id", False), ("id", "pharmacy_hearing_facts", "fact_id", False))),
    "hearing-reuse.save": homecare_registry.write(pharmacy_reuse.write, level="clinical_draft",
        row_refs=(("visit", "visits", "visit_id", False), ("id", "pharmacy_hearing_facts", "fact_id", False))),
    "transcript-facts.batch": homecare_registry.write(pharmacy_transcript_clinical.write_facts_batch, level="clinical_draft",
        row_refs=_VISIT),
    "transcript-claim.resolve": homecare_registry.write(pharmacy_transcript_clinical.write_claim_resolution, level="clinical_draft",
        row_refs=_VISIT + (("supersedes", "pharmacy_transcript_claim_resolutions", "resolution_id", False),)),
    "transcript-night-link.save": homecare_registry.write(pharmacy_transcript_clinical.write_night_link, level="clinical_draft",
        row_refs=_VISIT_FACT),
    "transcript-followup.promise": homecare_registry.write(pharmacy_transcript_followup.write, level="clinical_draft",
        row_refs=_VISIT_FACT),
    "transcript-followup.reuse": homecare_registry.write(pharmacy_transcript_followup.write, level="clinical_confirm",
        row_refs=_VISIT_FACT),
    "transcript-followup.reconfirm": homecare_registry.write(pharmacy_transcript_followup.write, level="clinical_draft",
        row_refs=_VISIT),
    "transcript-followup.question": homecare_registry.write(pharmacy_transcript_followup.write, level="clinical_draft",
        row_refs=(("source_visit_id", "visits", "visit_id", False),
                  ("target_visit_id", "visits", "visit_id", False),
                  ("fact_id", "pharmacy_hearing_facts", "fact_id", False))),
    "transcript_candidate.decide": homecare_registry.write(pharmacy_transcript_candidates.write, level="clinical_confirm",
        row_refs=_VISIT + (("visit_id", "visits", "visit_id", False),)),
    "home-observation.save": homecare_registry.write(
        pharmacy_home_observations.write, level="nonclinical_write", dated_request_key=True,
        row_refs=(("visit_id", "visits", "visit_id", True),
                  ("supersedes", "pharmacy_home_observations", "observation_id", False))),
    **pharmacy_matching.WRITES,
    "discharge.save": homecare_registry.write(pharmacy_discharge.write, level="nonclinical_write"),
    "outcome.record": homecare_registry.write(pharmacy_outcomes.write, level="clinical_confirm",
        row_refs=(_INQUIRY_REF,
                  ("supersedes", "pharmacy_intervention_outcomes", "outcome_id", False),
                  ("carryover_id", "visit_carryovers", "carryover_id", False),
                  ("use_id", "pharmacy_intervention_outcomes", "outcome_id", True)),
        alternate=("record_id", _RECORD_OUTCOME_REFS)),
    **{"problem." + action: homecare_registry.write(problems.write, level="clinical_confirm")
       for action in ("create", "update", "close", "reopen", "link", "unlink")},
    "dispensing.create": homecare_registry.write(dispensing.write, level="nonclinical_write",
        row_refs=(("prescription", "pharmacy_prescriptions", "prescription_id", False),
                  ("episode_id", "pharmacy_visit_episodes", "episode_id", False))),
    "dispensing.step": homecare_registry.write(dispensing.write, level="nonclinical_write", row_refs=_DISPENSING_ORDER),
    "dispensing.schedule": homecare_registry.write(dispensing.write, level="nonclinical_write",
        row_refs=(("id", "pharmacy_dispensing_orders", "order_id", False),
                  ("episode_id", "pharmacy_visit_episodes", "episode_id", False))),
    "dispensing.cancel": homecare_registry.write(dispensing.write, level="nonclinical_write", row_refs=_DISPENSING_ORDER),
    "dispensing.issue": homecare_registry.write(dispensing.write, level="nonclinical_write", effect="output",
        row_refs=_DISPENSING_ORDER),
    "external-visit.accompany": homecare_registry.write(_write_external_visit_accompany, level="nonclinical_write",
        row_refs=(("id", "external_visits", "external_id", False),)),
    "building.confirm": homecare_registry.write(_write_building_confirm, level="nonclinical_write"),
    "joint-multi.confirm": homecare_registry.write(_write_joint_multi_confirm, level="nonclinical_write",
        row_refs=(("visit_id", "visits", "visit_id", False),)),
    "visit-record.create": homecare_registry.write(_write_visit_record_create, level="clinical_draft",
        row_refs=(("visit_id", "visits", "visit_id", True),)),
    "visit-record.update": homecare_registry.write(_write_visit_record_update, level="clinical_draft", row_refs=_VISIT_RECORD),
    "visit-record.confirm": homecare_registry.write(_write_visit_record_confirm, level="clinical_confirm",
        row_refs=_VISIT_RECORD),
    "visit-record.correct": homecare_registry.write(_write_visit_record_correct, level="clinical_confirm",
        row_refs=_VISIT_RECORD),
    "report.draft": homecare_registry.write(_write_report_draft, level="clinical_draft",
        row_refs=(("record_id", "pharmacy_visit_records", "record_id", False),)),
    "visit-report.prepare": homecare_registry.write(
        _write_visit_report_prepare, level="clinical_draft", transactional=False, idempotent=True,
        row_refs=(("record_id", "pharmacy_visit_records", "record_id", False),)),
    "report.confirm": homecare_registry.write(_write_report_confirm, level="clinical_confirm", row_refs=_REPORT),
    "report.provided": homecare_registry.write(_write_report_provided, level="nonclinical_write", row_refs=_REPORT),
    "care-plan-document.issue": homecare_registry.write(
        _write_care_plan_document_issue, level="nonclinical_write", effect="output",
        row_refs=(("plan_id", "pharmacy_care_plans", "plan_id", False),)),
    "drug-timeline.print": homecare_registry.write(_write_drug_timeline_print, level="nonclinical_write", effect="output"),
    "care-plan.create": homecare_registry.write(_write_care_plan_create, level="clinical_draft"),
    "care-plan.update": homecare_registry.write(_write_care_plan_update, level="clinical_draft", row_refs=_CARE_PLAN),
    "care-plan.confirm": homecare_registry.write(_write_care_plan_confirm, level="clinical_confirm", row_refs=_CARE_PLAN),
    "care-plan.revise": homecare_registry.write(_write_care_plan_revise, level="clinical_confirm", row_refs=_CARE_PLAN),
    "cooperation/enrollment.save": homecare_registry.write(_write_cooperation_enrollment_save, level="nonclinical_write"),
    "cooperation/profile.save": homecare_registry.write(_write_cooperation_profile_save, level="nonclinical_write"),
    "cooperation/profile.apply-patient": homecare_registry.write(_write_cooperation_profile_apply_patient, level="nonclinical_write"),
    "cooperation/case.create": homecare_registry.write(_write_cooperation_case_create, level="nonclinical_write"),
    "cooperation/case.update": homecare_registry.write(_write_cooperation_case_update, level="nonclinical_write",
        row_refs=(("id", "pharmacy_cooperation_cases", "case_id", False),)),
    "cooperation/contact.create": homecare_registry.write(_write_cooperation_contact_create, level="nonclinical_write"),
    "cooperation/contact.update": homecare_registry.write(_write_cooperation_contact_update, level="nonclinical_write",
        row_refs=(("id", "pharmacy_cooperation_direct_contacts", "contact_id", False),)),
    "cooperation/incident.create": homecare_registry.write(_write_cooperation_incident_create, level="nonclinical_write"),
    "cooperation/incident.update": homecare_registry.write(_write_cooperation_incident_update, level="nonclinical_write",
        row_refs=(("id", "pharmacy_cooperation_incidents", "incident_id", False),)),
    "prep-default.save": homecare_registry.write(_write_prep_default, level="nonclinical_write"),
    "prescription.create": homecare_registry.write(
        _write_prescription_create, level="nonclinical_write", dated_request_key=True,
        row_refs=(("copied_from", "pharmacy_prescriptions", "prescription_id", True),
                  ("receipt", "pharmacy_rx_receipts", "receipt_id", False))),
    "prescription.preview": homecare_registry.write(
        _write_prescription_preview, actor="none", transactional=False, idempotent=True, level="nonclinical_write",
        snapshot=True),
    "prescription.recheck": homecare_registry.write(
        evidence_resume.review, actor="none", transactional=False, level="nonclinical_write",
        row_refs=_PRESCRIPTION, snapshot=True),
    "prescription.reconcile-preview": homecare_registry.write(
        dispensing_api.preview, transactional=False, idempotent=True, level="nonclinical_write",
        row_refs=_RECONCILE_REFS, snapshot=True),
    "prescription.reconcile": homecare_registry.write(
        dispensing_api.reconcile, level="nonclinical_write", dated_request_key=True,
        row_refs=_RECONCILE_REFS),
    "prescription.update": homecare_registry.write(_write_prescription_update, level="nonclinical_write",
        row_refs=_PRESCRIPTION),
    # 写真の処理は DB を開かずに済ませてから呼ぶ。片はプロセスの中だけに持ち、何も書かない。
    "prescription.scan": homecare_registry.write(_write_prescription_scan, transactional=False,
                                                 level="nonclinical_write"),
    "prescription.scan-start": homecare_registry.write(_write_prescription_scan_start, actor="none",
                                                       transactional=False, idempotent=True, level="nonclinical_write"),
    "prescription.scan-discard": homecare_registry.write(_write_prescription_scan_discard, actor="none",
                                                         transactional=False, idempotent=True,
                                                         level="nonclinical_write"),
    "prescription.void": homecare_registry.write(_write_prescription_void, level="nonclinical_write",
        row_refs=(("id", "pharmacy_prescriptions", "prescription_id", False),
                  ("superseded_by", "pharmacy_prescriptions", "prescription_id", False))),
    "coverage.create": homecare_registry.write(_write_coverage_create, level="nonclinical_write"),
    "care-review.record": homecare_registry.write(_write_care_review, level="nonclinical_write",
        row_refs=(("coverage_id", "patient_coverages", "coverage_id", True),
                  ("certificate_id", "patient_files", "file_id", True),
                  ("share_card_id", "patient_files", "file_id", True))),
    "visit-tasks.save": homecare_registry.write(_write_visit_tasks, level="nonclinical_write",
        row_refs=(("id", "visits", "visit_id", False),)),
    "count-exception.create": homecare_registry.write(_write_count_exception_create, level="nonclinical_write"),
    "count-exception.update": homecare_registry.write(_write_count_exception_update, level="nonclinical_write",
        row_refs=_COUNT_EXCEPTION),
    "count-exception.end": homecare_registry.write(_write_count_exception_end, level="nonclinical_write",
        row_refs=_COUNT_EXCEPTION),
    "coverage.update": homecare_registry.write(_write_coverage_update, level="nonclinical_write",
        row_refs=(("id", "patient_coverages", "coverage_id", False),)),
    "prescription.copy-text": homecare_registry.write(_write_prescription_copy_text, level="nonclinical_write", effect="output",
        row_refs=_PRESCRIPTION),
    "chart-copy.text": homecare_registry.write(_write_chart_copy_text, level="nonclinical_write", effect="output",
        row_refs=_VISIT_RECORD),
    "chart-copy.mark": homecare_registry.write(_write_chart_copy_mark, level="nonclinical_write", row_refs=_VISIT_RECORD),
    "chart-copy.reverse": homecare_registry.write(_write_chart_copy_reverse, level="nonclinical_write",
        row_refs=(("id", "pharmacy_chart_copies", "copy_id", False),)),
    "report-copy.mark": homecare_registry.write(pharmacy_report_copy.mark, level="nonclinical_write",
        row_refs=(("id", "documents", "document_id", False),)),
    "report-copy.reverse": homecare_registry.write(pharmacy_report_copy.reverse, level="nonclinical_write",
        row_refs=(("id", "documents", "document_id", False),
                  ("copy_id", "pharmacy_report_copies", "copy_id", False))),
    "prescription.confirm-periods": homecare_registry.write(_write_prescription_confirm_periods, level="clinical_confirm",
        row_refs=_PRESCRIPTION),
    "residual.preview": homecare_registry.write(_write_residual_use, level="clinical_confirm", row_refs=_USE_REFS),
    "residual.use": homecare_registry.write(_write_residual_use, level="clinical_confirm", row_refs=_USE_REFS),
    "residual.cancel-use": homecare_registry.write(_write_residual_use, level="clinical_confirm", row_refs=_USE_REFS),
    "residual.save": homecare_registry.write(_write_residual, level="nonclinical_write",
        row_refs=(_RESIDUAL_REF, ("visit_id", "visits", "visit_id", True))),
    "residual.check": homecare_registry.write(_write_residual, level="nonclinical_write",
        row_refs=(("visit_id", "visits", "visit_id", True),)),
    "residual.take-back": homecare_registry.write(_write_residual, level="nonclinical_write", row_refs=(_RESIDUAL_REF,)),
    "residual.remove": homecare_registry.write(_write_residual, level="nonclinical_write", row_refs=(_RESIDUAL_REF,)),
    "inquiry.save": homecare_registry.write(_write_inquiry, level="nonclinical_write",
        row_refs=(_INQUIRY_REF,
                  ("residual_item_key", "pharmacy_residual_items", "item_key", True),
                  ("visit_id", "visits", "visit_id", True),
                  ("prescription_id", "pharmacy_prescriptions", "prescription_id", True))),
    "inquiry.send": homecare_registry.write(_write_inquiry, level="clinical_confirm", row_refs=(_INQUIRY_REF,)),
    "inquiry.answer": homecare_registry.write(_write_inquiry, level="nonclinical_write", row_refs=(_INQUIRY_REF,)),
    "inquiry.resolve": homecare_registry.write(_write_inquiry, level="clinical_confirm",
        row_refs=(_INQUIRY_REF, ("reflected_prescription_id", "pharmacy_prescriptions", "prescription_id", False))),
    "inquiry.withdraw": homecare_registry.write(_write_inquiry, level="nonclinical_write", row_refs=(_INQUIRY_REF,)),
    "receipt.record": homecare_registry.write(_write_receipt, level="nonclinical_write",
        row_refs=(("visit_id", "visits", "visit_id", True), ("file_id", "patient_files", "file_id", True))),
    "receipt.link": homecare_registry.write(_write_receipt, level="nonclinical_write",
        row_refs=(("id", "pharmacy_rx_receipts", "receipt_id", False),
                  ("prescription", "pharmacy_prescriptions", "prescription_id", False))),
    "receipt.instruction": homecare_registry.write(_write_receipt, level="nonclinical_write", row_refs=_RECEIPT),
    "receipt.unlink": homecare_registry.write(_write_receipt, level="nonclinical_write", row_refs=_RECEIPT),
    "receipt.cancel": homecare_registry.write(_write_receipt, level="nonclinical_write", row_refs=_RECEIPT),
    # Any staff member may record a count; confirming it asks for clinical_confirm itself.
    "supply-observation.save": homecare_registry.write(_write_supply_observation, level="nonclinical_write",
        row_refs=(("visit_id", "visits", "visit_id", True),
                  ("basis_prescription_id", "pharmacy_prescriptions", "prescription_id", True))),
    "delivery.create": homecare_registry.write(_write_delivery_create, level="clinical_confirm",
        row_refs=(("order", "pharmacy_dispensing_orders", "order_id", False),
                  ("visit", "visits", "visit_id", True),
                  ("redelivers", "pharmacy_deliveries", "delivery_id", True))),
    "delivery.advance": homecare_registry.write(_write_delivery_advance, level="clinical_confirm",
        row_refs=(("id", "pharmacy_deliveries", "delivery_id", False),)),
    "delivery.assign": homecare_registry.write(_write_delivery_assign, level="clinical_confirm",
        row_refs=(("id", "pharmacy_deliveries", "delivery_id", False),
                  ("visit", "visits", "visit_id", False))),
    "residual-handover.confirm": homecare_registry.write(_write_handover_confirm, level="clinical_confirm",
        idempotent=True,
        row_refs=(("item", "pharmacy_residual_items", "item_key", False),
                  ("corrects", "pharmacy_handover_confirmations", "confirmation_id", True))),
    "supply.adjust": homecare_registry.write(_write_supply_adjust, level="clinical_confirm",
        row_refs=(("basis_prescription", "pharmacy_prescriptions", "prescription_id", False),
                  ("observation", "pharmacy_supply_observations", "observation_id", False))),
    "supply.clear": homecare_registry.write(_write_supply_clear, level="clinical_confirm",
        row_refs=(("id", "pharmacy_supply_adjustments", "adjustment_id", False),)),
    "drug-link.create": homecare_registry.write(_write_drug_link_create, level="clinical_confirm"),
    "drug-link.remove": homecare_registry.write(_write_drug_link_remove, level="clinical_confirm",
        row_refs=(("id", "pharmacy_drug_links", "link_id", False),)),
    "change-cause.create": homecare_registry.write(_write_change_cause_create, level="clinical_confirm",
        row_refs=(("prescription_id", "pharmacy_prescriptions", "prescription_id", False),
                  ("visit_id", "visits", "visit_id", False),
                  ("inquiry_id", "pharmacy_inquiries", "inquiry_id", False))),
    "change-cause.remove": homecare_registry.write(_write_change_cause_remove, level="clinical_confirm",
        row_refs=(("id", "pharmacy_change_causes", "cause_id", False),)),
    "source.merge": homecare_registry.write(_write_source_merge, level="nonclinical_write", office_wide=True),
    "source.unmerge": homecare_registry.write(_write_source_unmerge, level="nonclinical_write", office_wide=True),
    "source.backfill": homecare_registry.write(_write_source_backfill, level="nonclinical_write", office_wide=True),
    "prescription.restore": homecare_registry.write(_write_prescription_restore, level="nonclinical_write",
        row_refs=_PRESCRIPTION),
    "adopted-drug.add": homecare_registry.write(_write_adopted_drug_add, level="nonclinical_write"),
    "adopted-drug.remove": homecare_registry.write(_write_adopted_drug_remove, level="nonclinical_write"),
    "adopted-drug.preview": homecare_registry.write(_adopted_drug_preview, actor="none", transactional=False,
                                                   idempotent=True, level="nonclinical_write"),
    "adopted-drug.import": homecare_registry.write(_write_adopted_drug_import, level="nonclinical_write"),
    "checklist.decide": homecare_registry.write(_write_checklist_decide, level="clinical_confirm"),
    "usage-preset.create": homecare_registry.write(_write_usage_preset_create, level="nonclinical_write"),
    "usage-preset.update": homecare_registry.write(_write_usage_preset_update, level="nonclinical_write"),
    "usage-preset.remove": homecare_registry.write(_write_usage_preset_remove, level="nonclinical_write"),
    "read-mapping.remove": homecare_registry.write(_write_read_mapping_remove, level="nonclinical_write", office_wide=True),
    "usage-preset.restore": homecare_registry.write(_write_usage_preset_restore, level="nonclinical_write"),
    "usage-preset.reorder": homecare_registry.write(_write_usage_preset_reorder, level="nonclinical_write"),
    "usage-preset.preview": homecare_registry.write(_usage_preset_preview, actor="none", transactional=False,
                                                   idempotent=True, level="nonclinical_write"),
    "usage-preset.import": homecare_registry.write(_write_usage_preset_import, level="nonclinical_write"),
    "visit-run.progress": homecare_registry.write(visit_run.write, level="nonclinical_write", row_refs=_VISIT),
    "visit-run.save": homecare_registry.write(visit_run.write, level="nonclinical_write", row_refs=_VISIT),
    "visit-run.block": homecare_registry.write(visit_run.write, level="nonclinical_write", row_refs=_VISIT),
    "visit-run.finish": homecare_registry.write(visit_run.write, level="clinical_confirm", row_refs=_VISIT),
    "episode.create": homecare_registry.write(_write_episode_create, level="nonclinical_write",
        row_refs=(("visit_id", "visits", "visit_id", True),)),
    "episode.update": homecare_registry.write(_write_episode_update, level="nonclinical_write",
        row_refs=(("id", "pharmacy_visit_episodes", "episode_id", False),)),
    # Finishing the visit, and completing an audit, a drug history or a report, ask for clinical_confirm themselves.
    "episode.transition": homecare_registry.write(_write_episode_transition, level="nonclinical_write",
        row_refs=(("episode_id", "pharmacy_visit_episodes", "episode_id", False),)),
    "work_item.create": homecare_registry.write(_write_work_item_create, level="nonclinical_write",
        row_refs=(("episode_id", "pharmacy_visit_episodes", "episode_id", True),)),
    "work_item.update": homecare_registry.write(_write_work_item_update, level="nonclinical_write", row_refs=_WORK_ITEM),
    "work_item.assign": homecare_registry.write(_write_work_item_assign, level="nonclinical_write", row_refs=_WORK_ITEM),
    "work_item.transition": homecare_registry.write(_write_work_item_transition, level="nonclinical_write",
        row_refs=_WORK_ITEM),
}


# Derived compatibility indexes for the exhaustive route classification checks.
_WRITE_ROW_REFS = homecare_registry.row_references(WRITES)
_OFFICE_WIDE_WRITES = frozenset(op for op, entry in WRITES.items() if entry["scope"].office_wide)
ROUTES = homecare_registry.ModuleRoutes(READS, WRITES, patient_keys=("patient_a", "patient_b"),
                                        write_context=_pending_reads)


REGISTER_WORK_SECTIONS = frozenset({"prescriptions", "sources", "reports"})
REGISTER_ENTRIES = {
    "all": frozenset(),
    "prescriptions": frozenset({"prescriptions", "sources"}),
    "records": frozenset(),
    "reports": frozenset({"reports"}),
}


def register_sections(db, ctx, patient_id, *, focus=None, entry=None, actor=None):
    """First pages shown together in the pharmacy part of the patient information tab."""
    patient = {"patient": str(patient_id)}
    by_id = {"patient_id": str(patient_id)}
    requests = {key: patient for key in ("coverages", "count-exceptions",
                                         "cooperation/enrollment", "cooperation/cases", "cooperation/events",
                                         "cooperation/profile", "cooperation/contacts", "cooperation/incidents")}
    requests.update({"previsit-sheet": {**patient, "part": "primary"},
                     "requirements": {**patient, "month": visits.site_today()[:7]},
                     "care-plan-materials": {**patient, "summary": "1"},
                     "prescriptions": {**patient, "offset": "0", "previous": "1"}, "sources": {},
                     "reports": {**by_id, "summary": "1"}, "care-plans": by_id})
    if entry is not None and entry in REGISTER_ENTRIES:
        # Only the report shortcut shows a list. The normal register links to that page.
        if entry != "reports":
            del requests["reports"]
        if actor is not None and not (ctx.actor_context or {}).get("staff_id"):
            requests["prescriptions"]["actor"] = str(actor)
        active = REGISTER_ENTRIES[entry]
        requests = {name: params for name, params in requests.items()
                    if (name in active) == (focus == "work")}
    elif focus in ("work", "rest"):
        requests = {name: params for name, params in requests.items()
                    if (name in REGISTER_WORK_SECTIONS) == (focus == "work")}
    return homecare_registry.initial_reads(db, ctx, READS, requests)


def guidance_visit(db, patient_id, module, *, before=None):
    """Only a completed care visit with a confirmed, filled guidance field can anchor a comparison."""
    kinds, args = in_values(module.record_kinds)
    rows = db.execute(
        "SELECT v.visit_id,v.visit_date,v.kind,v.start_time,v.actual_start_time,v.version,r.record_id,"
        "r.version AS record_version,r.guidance FROM pharmacy_visit_records r "
        "JOIN visits v ON v.patient_id=r.patient_id AND v.visit_id=r.visit_id "
        f"WHERE r.patient_id=? AND r.status='confirmed' AND v.status='done' AND v.kind IN ({kinds}) "
        "AND r.guidance<>''" + visits.BEFORE_VISIT +
        "ORDER BY v.visit_date DESC,COALESCE(v.actual_start_time,v.start_time) DESC,v.visit_id DESC",
        (patient_id, *args, *(before or visits.comparison_limit())))
    for row in rows:
        visit = dict(row)
        if visit.pop("guidance").strip():
            return visit
    return None


def compact_chat_workspace(db, patient_id):
    """Prescription history shown alongside chat messages."""
    return {"prescription_events": copying.timeline_events(db, patient_id, limit=14)}


def chat_workspace(db, patient_id):
    """The pharmacy module's read-only material for the care-board chat workspace."""
    return {**compact_chat_workspace(db, patient_id),
            "expected": pharmacy_expected.expected_with_width(db, patient_id)}


def sheet(db, patient_id):
    """The pharmacy part of the visit sheet: prescriptions, insurance and cooperative-pharmacy state."""
    import homecare_visits
    today = homecare_visits.site_today()
    enrollment = cooperation.enrollment_for_sheet(db, patient_id)
    return {"label": "最近の処方", "prescriptions": prescriptions.effective_for_patient(db, patient_id, limit=3),
            "coverage": coverages.on_day(db, patient_id, today), "coverage_on": today,
            "billing": care_reviews.of_patient(db, patient_id, today),
            "count_exception": patient_id in count_exceptions.on_day_of(db, [patient_id], today),
            "cooperation_enrollment": enrollment,
            "cooperation_profile": cooperation.profile_of(db, patient_id),
            **cooperation.sheet_summary(db, patient_id)}
