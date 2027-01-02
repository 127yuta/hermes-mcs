"""まちそいの静的ファイルを認証後に少ない接続で配信する。"""
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
import gzip
import hashlib
from pathlib import Path
import re
import threading
from types import MappingProxyType


ASSETS = Path(__file__).resolve().parents[2] / "views" / "local_chat"
_HTML = "text/html; charset=utf-8"
_JS = "text/javascript; charset=utf-8"
_CSS = "text/css; charset=utf-8"
_ASSET_NAME = re.compile(r"[A-Za-z0-9_-]+\.(?:js|css)")


@dataclass(frozen=True)
class AssetGroup:
    """One owner's ordered static files inserted as a block before ``before``."""

    files: tuple[str, ...]
    before: str

    def __post_init__(self):
        if (not isinstance(self.files, tuple) or not self.files
                or any(not isinstance(name, str) or not _ASSET_NAME.fullmatch(name) for name in self.files)
                or not isinstance(self.before, str) or not _ASSET_NAME.fullmatch(self.before)):
            raise ValueError("malformed static asset group")


@dataclass(frozen=True)
class ModuleAssets:
    """The local-chat scripts and styles one occupation contributes."""

    scripts: tuple[AssetGroup, ...] = ()
    styles: tuple[AssetGroup, ...] = ()

    def __post_init__(self):
        if (not isinstance(self.scripts, tuple) or not isinstance(self.styles, tuple)
                or any(not isinstance(group, AssetGroup) for group in (*self.scripts, *self.styles))):
            raise ValueError("malformed module static assets")


@dataclass(frozen=True)
class AssetLayout:
    """One module configuration's resolved order and the owner of every file."""

    scripts: tuple[str, ...]
    styles: tuple[str, ...]
    owners: Mapping[str, str]

_CORE_SCRIPTS = (
    'ui_kit.js',
    'homecare_registry.js',
    'app_runtime.js',
    'app.js',
    'panels.js',
    'ops.js',
    'boot.js',
    'visit_audio_review.js',
    'today.js',
    'editor_drafts.js',
    'record_forms.js',
    'clinical.js',
    'patient_profile.js',
    'visit_memos.js',
    'visit_audio.js',
    'visit_transcript.js',
    'series.js',
    'absences.js',
    'coordination.js',
    'organizations.js',
    'professional_review.js',
    'relationships.js',
    'patient_files.js',
    'patient_workflows.js',
    'contact_topics.js',
    'contacts.js',
    'received_documents.js',
    'communications.js',
    'state_actions.js',
    'month_calendar.js',
    'visit_companions.js',
    'patient_visits.js',
    'visit_run.js',
    'facility_residents.js',
    'facility_sheet.js',
    'facilities.js',
    'round_planner.js',
    'office_screens.js',
    'staff.js',
    'urgent.js',
    'suggestions.js',
    'schedule_checks.js',
    'audio_ops.js',
    'audio_manager.js',
    'office_status.js',
    'llm_status.js',
    'llm_keys.js',
    'model_runs.js',
    'system_news.js',
    'map_settings.js',
    'office_calendar.js',
    'document_adaptations.js',
    'install_settings.js',
    'settings.js',
    'monthly_outputs.js',
    'recipient_output.js',
    'statistics.js',
    'meetings.js',
    'visit_map.js',
    'visit_route.js',
    'schedule_slots.js',
    'schedule.js',
    'resident_session.js',
    'duty.js',
    'notice_outbox.js',
    'office_board.js',
    'sites.js',
    'partners.js',
    'cover_proposals.js',
    'online_meetings.js',
    'meeting_inquiries.js',
    'sheet_issues.js',
    'assignment_proposals.js',
    'shifts.js',
    'external_ids.js',
    'import_status.js',
    'referrals.js',
    'disasters.js',
    'building_counts.js',
    'homecare.js',
    'link_intake.js',
    'patient_tags.js',
    'patient_sheet.js',
    'patient_coverages.js',
    'patient_register.js',
    'operations.js',
    'document_paper.js',
    'document_editor.js',
    'document_review.js',
    'document_delivery.js',
    'patient_documents.js',
    'patient_evidence_search.js',
    'search_all.js',
    'summary.js',
    'notifications.js',
    'collab.js',
    'collab_composer.js',
    'collab_feed.js',
    'chat_patient.js',
    'chat.js',
)

_CORE_STYLES = (
    'style.css', 'mcs.css', 'homecare.css', 'patient_profile.css',
    'contact_topics.css', 'visit_map.css',
)

_PHARMACY_MAIN_SCRIPTS = (
    'pharmacy_parts.js', 'pharmacy_flow.js', 'pharmacy_life.js',
    'pharmacy_visit_effort.js', 'pharmacy_onsite_checks.js', 'pharmacy_visit_handoff.js',
    'pharmacy_home_observations.js', 'pharmacy_life_timeline.js', 'pharmacy_lines.js',
    'pharmacy_drugs.js', 'pharmacy_usage_presets.js', 'pharmacy_directions.js',
    'pharmacy_rp_table.js', 'pharmacy_rx_batches.js', 'pharmacy_schedule_fields.js',
    'pharmacy_infusion_fields.js', 'pharmacy_preparation_fields.js', 'pharmacy_injection_view.js',
    'pharmacy_prn_view.js', 'pharmacy_dose_view.js', 'pharmacy_mixture_view.js',
    'pharmacy_schedule_view.js', 'pharmacy_schedule_diff.js', 'pharmacy_dose_table.js',
    'pharmacy_prep_plan.js', 'pharmacy_prep_batch.js', 'pharmacy_prep.js',
    'pharmacy_defaults.js', 'pharmacy_scan.js', 'pharmacy_read_matches.js',
    'pharmacy_read_review.js', 'pharmacy_read_focus.js', 'pharmacy_registration.js',
    'pharmacy_editor.js', 'pharmacy_receipts.js', 'pharmacy_wishes.js',
    'pharmacy_rounds.js', 'pharmacy_problem_candidates.js', 'pharmacy_goals.js',
    'pharmacy_outcomes.js', 'pharmacy_inquiries.js', 'pharmacy_residuals.js',
    'pharmacy_matching.js', 'pharmacy_history.js', 'pharmacy_change_impact.js',
    'pharmacy_change_worklist.js', 'pharmacy_change_reasons.js', 'pharmacy_time_axis.js',
    'pharmacy_drug_timeline.js', 'pharmacy_care_reviews.js', 'pharmacy_visit_tasks.js',
    'pharmacy_insurance.js', 'pharmacy_requirements.js', 'pharmacy_brief_digest.js',
    'pharmacy_discharge.js', 'pharmacy_problems.js', 'pharmacy_symptoms.js',
    'pharmacy_state.js', 'pharmacy_transcript_followup.js', 'pharmacy_previsit.js',
    'pharmacy_visit_run.js', 'pharmacy_routes.js', 'pharmacy_visit_choices.js',
    'pharmacy_hearing_organize.js', 'pharmacy_reuse.js', 'pharmacy_transcript_clinical.js',
    'pharmacy_hearings.js', 'pharmacy_record_checklist.js', 'pharmacy_chart_copy.js',
    'pharmacy_report_outputs.js', 'pharmacy_transcript_candidates.js', 'pharmacy_conversation.js',
    'pharmacy_records.js', 'pharmacy_documents.js', 'pharmacy_report_set.js',
    'pharmacy_plans.js', 'pharmacy_reports.js', 'pharmacy_cooperation.js',
    'pharmacy.js', 'pharmacy_dispensing.js',
)

# Static ownership is explicit data, never inferred from a filename prefix. Each group names the existing
# position it occupies; the default pharmacy layout must stay byte-for-byte compatible with the historical page.
MODULE_ASSETS = {
    "pharmacy": ModuleAssets(
        scripts=(AssetGroup(("pharmacy_interventions.js",), "statistics.js"),
                 AssetGroup(_PHARMACY_MAIN_SCRIPTS, "search_all.js")),
        styles=(AssetGroup(("pharmacy_prescription.css", "pharmacy_change_review.css", "pharmacy_hearings.css", "pharmacy_state.css"),
                           "contact_topics.css"),
                AssetGroup(("pharmacy_life.css", "pharmacy_interventions.css", "pharmacy_onsite.css",
                            "change_worklist.css"), "visit_map.css")),
    ),
    "clinic": ModuleAssets(
        scripts=(AssetGroup(("clinic.js",), "search_all.js"),),
        styles=(AssetGroup(("clinic.css",), "contact_topics.css"),),
    ),
}


def _assets_key(assets):
    if (not isinstance(assets, Mapping) or any(not isinstance(owner, str) or not owner for owner in assets)
            or any(not isinstance(declaration, ModuleAssets) for declaration in assets.values())):
        raise ValueError("malformed static asset owners")
    return tuple((owner, assets[owner]) for owner in sorted(assets))


def _insert_groups(base, contributions, kind):
    """Insert every declared block before its named anchor, detecting collisions and dependency cycles."""
    result = list(base)
    if len(set(result)) != len(result) or any(not name.endswith("." + kind) for name in result):
        raise ValueError(f"malformed core {kind} assets")
    owners = {name: "core" for name in result}
    pending = []
    for owner, group in contributions:
        for name in group.files:
            if not name.endswith("." + kind):
                raise ValueError(f"{name}: not a {kind} asset")
            if name in owners:
                raise ValueError(f"{name}: static asset declared by two owners")
            owners[name] = owner
        pending.append((owner, group))
    while pending:
        waiting = []
        progress = False
        pending_names = {name for _, group in pending for name in group.files}
        for owner, group in pending:
            if group.before in result:
                at = result.index(group.before)
                result[at:at] = group.files
                progress = True
            elif group.before in pending_names:
                waiting.append((owner, group))
            else:
                raise ValueError(f"{group.before}: unknown {kind} asset anchor")
        if not progress:
            raise ValueError(f"cyclic {kind} asset order")
        pending = waiting
    return tuple(result), owners


def _resolve_layout(enabled, assets):
    scripts, script_owners = _insert_groups(
        _CORE_SCRIPTS,
        [(owner, group) for owner in enabled for group in assets.get(owner, ModuleAssets()).scripts],
        "js")
    styles, style_owners = _insert_groups(
        _CORE_STYLES,
        [(owner, group) for owner in enabled for group in assets.get(owner, ModuleAssets()).styles],
        "css")
    return AssetLayout(scripts, styles, MappingProxyType({**script_owners, **style_owners}))


_CACHE_LIMIT = 16
_LAYOUTS = OrderedDict()
_RESIDENT_PAGES = OrderedDict()
_CACHE_LOCK = threading.RLock()


def _cached(cache, key, build):
    """A small bounded cache; asset configurations are few, but caller input is never a growth vector."""
    with _CACHE_LOCK:
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        if len(cache) >= _CACHE_LIMIT:
            cache.popitem(last=False)
        value = build()
        cache[key] = value
        return value


def asset_layout(enabled=("pharmacy",), assets=None):
    """Resolve once per enabled-module set. The answer is static code only: no patient or staff data."""
    if (isinstance(enabled, str) or not isinstance(enabled, (tuple, list)) or len(set(enabled)) != len(enabled)
            or any(not isinstance(owner, str) or not owner for owner in enabled)):
        raise ValueError("malformed enabled asset modules")
    key = (tuple(enabled), _assets_key(MODULE_ASSETS if assets is None else assets))
    return _cached(_LAYOUTS, key, lambda: _resolve_layout(key[0], dict(key[1])))


_DEFAULT_LAYOUT = asset_layout()
_SCRIPTS = _DEFAULT_LAYOUT.scripts
_STYLES = _DEFAULT_LAYOUT.styles
# Ownership is static per file, not per enabled set: a module's scripts keep their owner even when the
# module is off, so the script manifest can forbid core or other modules from using their globals.
_SCRIPT_OWNERS = dict(asset_layout(tuple(MODULE_ASSETS)).owners)
# A page outside the resident bundle has a global scope of its own: (served name, file) in load order. Only its
# last script is its own; the shared ones run there without the scripts they use on the resident page.
PAGE_SCRIPTS = {
    "developer.html": (("developer-ui.js", "ui_kit.js"), ("developer-news.js", "system_news.js"),
                       ("developer.js", "developer.js")),
}
FILES = {"": ("index.html", _HTML),
         "mcs-reactions.png": ("mcs-reactions.png", "image/png"),
         **{name: (name, _JS) for name in _SCRIPTS},
         **{name: (name, _CSS) for name in _STYLES}}
BUNDLES = {"workspace.js": _JS, "workspace.css": _CSS}
# The care board records a visit's conversation (visit_audio.js), so its page alone may ask for the microphone.
# Every other answer keeps the server's default of no microphone (mcs_local_chat._send).
PAGE_PERMISSIONS = ("Permissions-Policy", "microphone=(self)")


def _read_asset(name):
    """Read one declared static file, refusing an absent declaration target explicitly."""
    path = ASSETS / name
    if not path.is_file():
        raise ValueError(f"missing static asset: {name}")
    return path.read_bytes()


def _combine(page, names, tag, bundle, separator):
    """Replace one contiguous block. Never concatenate around other markup or read a URL from HTML."""
    allowed = {tag.format(name): name for name in names}
    lines = [line for line in page.splitlines() if line.strip() in allowed]
    block = "\n".join(lines)
    if len(lines) != len(allowed) or {line.strip() for line in lines} != set(allowed) or block not in page:
        raise ValueError(f"invalid static asset block: {bundle}")
    body = separator.join(_read_asset(allowed[line.strip()]) for line in lines)
    return page.replace(block, "  " + tag.format(bundle), 1), body


def _replace_block(page, names, tag, pattern):
    """Put one configuration's exact tags in the page's single static asset block."""
    lines = page.splitlines(keepends=True)
    found = [index for index, line in enumerate(lines) if pattern.fullmatch(line.rstrip("\n"))]
    if not found or found != list(range(found[0], found[-1] + 1)):
        raise ValueError("invalid static asset block in index.html")
    replacement = "".join("  " + tag.format(name) + "\n" for name in names)
    return "".join(lines[:found[0]]) + replacement + "".join(lines[found[-1] + 1:])


_STYLE_TAG = '<link rel="stylesheet" href="{}">'
_SCRIPT_TAG = '<script src="{}" defer></script>'
_STYLE_LINE = re.compile(r'  <link rel="stylesheet" href="[A-Za-z0-9_-]+\.css">')
_SCRIPT_LINE = re.compile(r'  <script src="[A-Za-z0-9_-]+\.js" defer></script>')


def page_html(layout):
    """The unbundled page for one already resolved static layout."""
    page = (ASSETS / "index.html").read_text(encoding="utf-8")
    page = _replace_block(page, layout.styles, _STYLE_TAG, _STYLE_LINE)
    return _replace_block(page, layout.scripts, _SCRIPT_TAG, _SCRIPT_LINE)


def _module_configuration(modules):
    """Names and static declarations for module objects or names; absent declarations mean no owned assets."""
    if modules is None:
        return ("pharmacy",), MODULE_ASSETS
    if isinstance(modules, str) or not isinstance(modules, (tuple, list)):
        raise ValueError("malformed asset modules")
    declarations = dict(MODULE_ASSETS)
    names = []
    for module in modules:
        if isinstance(module, str):
            names.append(module)
            continue
        name = getattr(module, "name", None)
        if not isinstance(name, str) or not name:
            raise ValueError("malformed asset module")
        declaration = getattr(module, "local_chat_assets", None)
        if declaration is not None:
            if not isinstance(declaration, ModuleAssets):
                raise ValueError("malformed module static assets")
            declarations[name] = declaration
        names.append(name)
    return tuple(names), declarations


def _build_resident_page(key):
    enabled, declarations = key
    layout = asset_layout(enabled, dict(declarations))
    page = page_html(layout)
    page, styles = _combine(page, layout.styles, _STYLE_TAG, "workspace.css", b"\n")
    page, scripts = _combine(page, layout.scripts, _SCRIPT_TAG, "workspace.js", b"\n;\n")
    files = {"": page.encode("utf-8"), "workspace.css": styles, "workspace.js": scripts}
    result = {}
    for name, data in files.items():
        compressed = gzip.compress(data, compresslevel=5, mtime=0)
        tags = (_etag(data), _etag(compressed)) if name in BUNDLES else None
        result[name] = (data, compressed, tags)
    return result


def _resident_page(key):
    return _cached(_RESIDENT_PAGES, key, lambda: _build_resident_page(key))


def _configuration_key(modules):
    enabled, declarations = _module_configuration(modules)
    return enabled, _assets_key(declarations)


def resident_page(modules=None):
    """Build once per service process and module configuration. Only static files can ever be compressed together."""
    return _resident_page(_configuration_key(modules))


def build_hash(modules=None):
    """A non-secret label covering the resident HTML, CSS and JS bundles of this module configuration."""
    page = resident_page() if modules is None else resident_page(modules)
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


def serves(route, modules=None):
    """Whether one already routed static name belongs to this module configuration."""
    if not route or route in BUNDLES:
        return True
    enabled, declarations = _configuration_key(modules)
    layout = asset_layout(enabled, dict(declarations))
    if route in layout.scripts or route in layout.styles:
        return True
    if route in _SCRIPTS or route in _STYLES:
        return False
    return route in FILES


def content(route, resident, encodings, *, bundled=False, modules=None):
    """Return the bytes, media type and headers for an already authorized static file."""
    key = _configuration_key(modules)
    if (resident or bundled) and (not route or route in BUNDLES):
        data, compressed, tags = _resident_page(key)[route]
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
    if not route:
        enabled, declarations = key
        layout = asset_layout(enabled, dict(declarations))
        return page_html(layout).encode("utf-8"), _HTML, (PAGE_PERMISSIONS,)
    enabled, declarations = key
    layout = asset_layout(enabled, dict(declarations))
    if route in layout.scripts:
        name, mime = route, _JS
    elif route in layout.styles:
        name, mime = route, _CSS
    elif route in _SCRIPTS or route in _STYLES:
        raise KeyError(route)
    else:
        name, mime = FILES[route]
    return _read_asset(name), mime, (PAGE_PERMISSIONS,) if not route else ()
