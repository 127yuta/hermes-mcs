"""まちそいの静的ファイルを認証後に少ない接続で配信する。"""
from functools import cache
import gzip
import hashlib
from pathlib import Path


ASSETS = Path(__file__).resolve().parents[2] / "views" / "local_chat"
_HTML = "text/html; charset=utf-8"
_JS = "text/javascript; charset=utf-8"
_CSS = "text/css; charset=utf-8"
# The server allowlist is also the load order for the generated block in index.html.
_PHARMACY_SCRIPTS = (
    "pharmacy_parts.js", "pharmacy_flow.js", "pharmacy_life.js",
    "pharmacy_visit_effort.js", "pharmacy_onsite_checks.js", "pharmacy_visit_handoff.js",
    "pharmacy_home_observations.js", "pharmacy_life_timeline.js", "pharmacy_lines.js",
    "pharmacy_drugs.js", "pharmacy_usage_presets.js", "pharmacy_directions.js",
    "pharmacy_rp_table.js", "pharmacy_rx_batches.js", "pharmacy_schedule_fields.js",
    "pharmacy_infusion_fields.js", "pharmacy_preparation_fields.js", "pharmacy_injection_view.js", "pharmacy_prn_view.js", "pharmacy_dose_view.js",
    "pharmacy_mixture_view.js",
    "pharmacy_schedule_view.js", "pharmacy_schedule_diff.js", "pharmacy_dose_table.js",
    "pharmacy_prep_plan.js", "pharmacy_prep_batch.js", "pharmacy_prep.js", "pharmacy_defaults.js", "pharmacy_scan.js",
    "pharmacy_read_matches.js", "pharmacy_read_review.js", "pharmacy_read_focus.js",
    "pharmacy_registration.js", "pharmacy_editor.js", "pharmacy_receipts.js",
    "pharmacy_wishes.js", "pharmacy_rounds.js", "pharmacy_problem_candidates.js",
    "pharmacy_goals.js", "pharmacy_outcomes.js", "pharmacy_inquiries.js",
    "pharmacy_residuals.js", "pharmacy_matching.js", "pharmacy_history.js",
    "pharmacy_change_impact.js", "pharmacy_change_worklist.js", "pharmacy_change_reasons.js",
    "pharmacy_time_axis.js", "pharmacy_drug_timeline.js", "pharmacy_care_reviews.js",
    "pharmacy_visit_tasks.js",
    "pharmacy_insurance.js", "pharmacy_requirements.js", "pharmacy_brief_digest.js",
    "pharmacy_discharge.js", "pharmacy_problems.js", "pharmacy_symptoms.js",
    "pharmacy_state.js", "pharmacy_transcript_followup.js", "pharmacy_previsit.js", "pharmacy_visit_run.js",
    "pharmacy_routes.js", "pharmacy_visit_choices.js", "pharmacy_hearing_organize.js",
    "pharmacy_reuse.js", "pharmacy_transcript_clinical.js", "pharmacy_hearings.js", "pharmacy_record_checklist.js",
    "pharmacy_chart_copy.js", "pharmacy_report_outputs.js", "pharmacy_transcript_candidates.js", "pharmacy_conversation.js",
    "pharmacy_records.js", "pharmacy_documents.js", "pharmacy_report_set.js",
    "pharmacy_plans.js", "pharmacy_reports.js", "pharmacy_cooperation.js",
    "pharmacy.js", "pharmacy_dispensing.js",
)
_SCRIPTS = (
    "ui_kit.js", "homecare_registry.js", "app_runtime.js", "app.js", "patient_now.js", "panels.js", "ops.js", "boot.js", "visit_audio_review.js", "today.js", "editor_drafts.js", "record_forms.js", "clinical.js", "patient_profile.js",
    "visit_memos.js", "visit_audio.js", "visit_transcript.js", "series.js", "absences.js", "coordination.js", "organizations.js", "professional_review.js",
    "relationships.js", "patient_files.js", "patient_workflows.js", "contact_topics.js", "contacts.js", "received_documents.js", "communications.js", "state_actions.js", "month_calendar.js", "visit_companions.js", "patient_visits.js", "visit_run.js", "facility_residents.js",
    "facility_sheet.js", "facilities.js", "round_planner.js", "office_screens.js", "staff.js", "urgent.js", "suggestions.js",
    "schedule_checks.js", "audio_ops.js", "audio_manager.js", "office_status.js", "llm_status.js", "llm_keys.js", "model_runs.js", "system_news.js", "map_settings.js", "office_calendar.js", "document_adaptations.js", "install_settings.js", "settings.js", "monthly_outputs.js", "recipient_output.js", "pharmacy_interventions.js",
    "statistics.js", "meetings.js", "visit_map.js", "visit_route.js", "schedule_slots.js", "schedule.js", "resident_session.js", "homecare.js", "link_intake.js", "patient_tags.js", "patient_sheet.js", "patient_coverages.js", "patient_register.js", "operations.js", "document_paper.js", "document_editor.js", "document_review.js", "document_delivery.js", "patient_documents.js", "patient_evidence_search.js",
    *_PHARMACY_SCRIPTS,
    "search_all.js", "summary.js",
    "notifications.js", "collab.js", "collab_composer.js", "collab_feed.js", "chat_patient.js", "chat.js",
)
# A page outside the resident bundle has a global scope of its own: (served name, file) in load order. Only its
# last script is its own; the shared ones run there without the scripts they use on the resident page.
PAGE_SCRIPTS = {
    "developer.html": (("developer-ui.js", "ui_kit.js"), ("developer-news.js", "system_news.js"),
                       ("developer.js", "developer.js")),
}
_STYLES = ("style.css", "mcs.css", "homecare.css", "patient_profile.css",
           "pharmacy_change_review.css", "pharmacy_hearings.css", "pharmacy_state.css", "contact_topics.css",
           "pharmacy_life.css", "pharmacy_interventions.css", "pharmacy_onsite.css", "change_worklist.css",
           "visit_map.css")
FILES = {"": ("index.html", _HTML),
         "mcs-reactions.png": ("mcs-reactions.png", "image/png"),
         **{name: (name, _JS) for name in _SCRIPTS},
         **{name: (name, _CSS) for name in _STYLES}}
BUNDLES = {"workspace.js": _JS, "workspace.css": _CSS}
# The care board records a visit's conversation (visit_audio.js), so its page alone may ask for the microphone.
# Every other answer keeps the server's default of no microphone (mcs_local_chat._send).
PAGE_PERMISSIONS = ("Permissions-Policy", "microphone=(self)")


def _combine(page, names, tag, bundle, separator):
    """Replace one contiguous block. Never concatenate around other markup or read a URL from HTML."""
    allowed = {tag.format(name): name for name in names}
    lines = [line for line in page.splitlines() if line.strip() in allowed]
    block = "\n".join(lines)
    if len(lines) != len(allowed) or {line.strip() for line in lines} != set(allowed) or block not in page:
        raise ValueError(f"invalid static asset block: {bundle}")
    body = separator.join((ASSETS / allowed[line.strip()]).read_bytes() for line in lines)
    return page.replace(block, "  " + tag.format(bundle), 1), body


@cache
def resident_page():
    """Build once per service process. Only static files can ever be compressed together."""
    page = (ASSETS / "index.html").read_text(encoding="utf-8")
    page, styles = _combine(page, _STYLES, '<link rel="stylesheet" href="{}">', "workspace.css", b"\n")
    page, scripts = _combine(page, _SCRIPTS, '<script src="{}" defer></script>', "workspace.js", b"\n;\n")
    files = {"": page.encode("utf-8"), "workspace.css": styles, "workspace.js": scripts}
    result = {}
    for name, data in files.items():
        compressed = gzip.compress(data, compresslevel=5, mtime=0)
        tags = (_etag(data), _etag(compressed)) if name in BUNDLES else None
        result[name] = (data, compressed, tags)
    return result


def build_hash():
    """A non-secret label covering the resident HTML, CSS and JS bundles."""
    page = resident_page()
    digest = hashlib.sha256()
    for name in ("", "workspace.css", "workspace.js"):
        digest.update(name.encode("ascii"))
        digest.update(b"\0")
        digest.update(page[name][0])
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def _etag(data):
    """A strong tag of the exact bytes sent. Each content coding has its own representation."""
    return '"' + hashlib.sha256(data).hexdigest()[:32] + '"'


def etag_matches(header, etag):
    """Whether one If-None-Match header matches this strong tag under GET semantics."""
    if not header:
        return False
    return any(part.strip() in ("*", etag, "W/" + etag) for part in header.split(","))


def content(route, resident, encodings, *, bundled=False):
    """Return the bytes, media type and headers for an already authorized static file."""
    if (resident or bundled) and (not route or route in BUNDLES):
        data, compressed, tags = resident_page()[route]
        mime = BUNDLES.get(route, _HTML)
        headers = (("Vary", "Accept-Encoding"),) + ((PAGE_PERMISSIONS,) if not route else ())
        # Use the explicit, unweighted browser token. Fall back to identity for unknown preferences.
        gzipped = any(part.strip().lower() == "gzip" for value in encodings for part in value.split(","))
        body = compressed if gzipped else data
        if gzipped:
            headers += (("Content-Encoding", "gzip"),)
        # Capability URLs must stay no-store, including their static bundles.
        if resident and tags:
            # The bundles hold no session or patient data. The browser may keep them, but must ask
            # again on every load, so an unchanged file costs a 304 and each request still passes
            # the sign-in check. The page itself stays no-store so a signed-out screen is never restored.
            headers += (("ETag", tags[gzipped]), ("Cache-Control", "private, no-cache"))
        return body, mime, headers
    name, mime = FILES[route]
    return (ASSETS / name).read_bytes(), mime, (PAGE_PERMISSIONS,) if not route else ()
