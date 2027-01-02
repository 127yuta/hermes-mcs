"""What a home-care module declares to the core: its migrations, qualifications, care-team roles and settings."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from inspect import signature
from pathlib import Path
import re

import homecare_contact_texts as contact_texts
import homecare_document_checks as document_checks
import homecare_document_contract as document_contract
from homecare_http import HttpRoutes
import homecare_inference_contract as inference_contract
import homecare_meeting_summary as meeting_summary
import homecare_module_hooks
import homecare_profile_fields
import homecare_registry
from homecare_report_contract import Report
from homecare_schema_contract import Table
from homecare_settings import CORE_SCHEMA
import homecare_states
from homecare_tables import TABLES as CORE_TABLES
import homecare_visit_limits as visit_limits_engine

VISIT_CAUSES = {"core.cause.routine": "定期", "core.cause.physician_order": "医師の指示",
                "core.cause.rx_change": "処方の変更", "core.cause.mcs_post": "MCS の投稿",
                "core.cause.phone": "電話", "core.cause.discharge": "退院", "core.cause.other": "その他"}

# Method codes the delivered-document ledger can store. A module chooses the ordered subset each of its
# document kinds offers; the ledger keeps these labels even for a historical method no longer offered.
DELIVERY_METHODS = {"hand": "手渡し", "bag": "薬袋に記載", "mail": "郵送", "other": "その他"}

# Qualifications more than one occupation employs. Holding one is recorded once, and it exists on an installation
# only while an enabled module names it in ``shared_qualifications``.
SHARED_QUALIFICATIONS = {"core.nurse": "看護師", "core.assistant_nurse": "准看護師", "core.physician": "医師"}

_NAME = re.compile(r"^[a-z][a-z0-9]{1,30}$")
_ERROR = re.compile(r"^[a-z][a-z0-9_]{1,62}$")
_LIMIT = re.compile(r"[a-z][a-z0-9_]{0,31}")
_GUIDE_TOPIC = re.compile(r"^[a-z][a-z0-9-]{1,30}$")


def read_hook(hook, *args):
    """What a module's optional read hook answers, or None when it raises anything.

    One occupation's failure must not take down the read the others share; the caller names the module as
    unreadable, so None is never a hook's way to say it has nothing."""
    try:
        return hook(*args)
    except Exception:  # the hook is the module's code, so no list of exception types covers it
        return None


@dataclass(frozen=True)
class Role:
    """A care-team role; ``requires`` lists the qualifications that may hold it."""
    label: str
    requires: tuple[str, ...]
    single: bool = True


@dataclass(frozen=True)
class SystemActor:
    """A non-human actor (a periodic job, an import); ``kinds`` are the audit kinds it may write, a code ending
    in ``.`` standing for every kind under it."""
    label: str
    kinds: tuple[str, ...]

    def writes(self, kind):
        return isinstance(kind, str) and any(kind == code or code.endswith(".") and kind.startswith(code)
                                             for code in self.kinds)


@dataclass(frozen=True)
class CountRule:
    """How visits of ``kinds`` are counted: ``visits`` one by one, or ``days`` with several on a date as one.

    The tally is per patient or staff member and per week (the module's ``week_first_day``) or month. With a
    ``limit``, a larger tally is a finding of the schedule checks; ``label`` names what is counted there."""
    kinds: tuple[str, ...]
    label: str
    unit: str = "visits"
    subject: str = "patient"
    period: str = "week"
    limit: int | None = None

    def __post_init__(self):
        if (not isinstance(self.kinds, tuple) or not self.kinds or not self.label
                or self.unit not in ("visits", "days") or self.subject not in ("patient", "staff")
                or self.period not in ("week", "month")
                or self.limit is not None and (type(self.limit) is not int or self.limit < 1)):
            raise ValueError("malformed count rule")


@dataclass(frozen=True)
class DueRule:
    """When the record of the next step is due while a workflow is in one state (#1190).

    Either ``days`` calendar days after the day the state was entered, or ``month_day`` (31 is the last day) of the
    month ``months_after`` the month a monthly workflow is for. A deadline on a day the office is closed stays
    (``keep``) or moves to the business day ``before`` or ``after`` it."""
    days: int | None = None
    month_day: int | None = None
    months_after: int = 0
    closed: str = "keep"

    def __post_init__(self):
        by_days = type(self.days) is int and 0 <= self.days <= 3660 and self.month_day is None and self.months_after == 0
        by_month = (self.days is None and type(self.month_day) is int and 1 <= self.month_day <= 31
                    and type(self.months_after) is int and 0 <= self.months_after <= 12)
        if not (by_days or by_month) or self.closed not in ("keep", "before", "after"):
            raise ValueError("malformed due rule")


@dataclass(frozen=True)
class Workflow:
    """A course of steps the core keeps for one patient, such as how far a care plan has come (#1190).

    ``states`` names every state; ``transitions`` has the shape ``homecare_states`` documents, and a state without a
    target ends the round, after which the next round may start. ``period`` is ``once``, or ``month`` for one that is
    expected every month. ``due`` gives the deadline of a state, and ``warn_days`` business days before it the
    deadline is called near. ``requires`` lists the qualifications that may move a patient into a state."""
    label: str
    states: dict[str, str]
    transitions: dict[str, frozenset[str]]
    initial: str
    period: str = "once"
    due: dict[str, DueRule] = field(default_factory=dict)
    warn_days: int = 0
    requires: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self):
        if (not all(isinstance(part, dict) for part in (self.states, self.transitions, self.due, self.requires))
                or not isinstance(self.label, str) or not self.label
                or not all(isinstance(state, str) and _LIMIT.fullmatch(state) and isinstance(label, str) and label
                           for state, label in self.states.items())
                or not homecare_states.well_formed(self.transitions) or set(self.transitions) != set(self.states)
                or self.initial not in self.states or self.period not in ("once", "month")
                or type(self.warn_days) is not int or not 0 <= self.warn_days <= 60):
            raise ValueError("malformed workflow")
        # An ended round has no next step, so a deadline there would stay overdue for ever.
        if any(not isinstance(rule, DueRule) or not self.transitions.get(state)
               or rule.month_day is not None and self.period != "month" for state, rule in self.due.items()):
            raise ValueError("malformed workflow deadline")
        if any(state not in self.states or not isinstance(codes, tuple) or not codes
               for state, codes in self.requires.items()):
            raise ValueError("malformed workflow qualification")


@dataclass(frozen=True)
class ReceivedKind:
    """A kind of document other offices send, whose received copies the core keeps (#1181).

    ``order`` marks a physician's order (#1182): its receipt names the physician and has its date and its period, no
    longer than ``max_days`` or ``max_months`` (homecare_orders.last_day). Only an order may have such a limit.
    ``warn_days`` names the module's own setting that holds how many calendar days before the end of its period a
    document is called near its end; without it only a period that has ended is told."""
    label: str
    order: bool = False
    max_days: int | None = None
    max_months: int | None = None
    warn_days: str | None = None

    def __post_init__(self):
        limits = [limit for limit in (self.max_days, self.max_months) if limit is not None]
        if (not isinstance(self.label, str) or not self.label or type(self.order) is not bool
                or len(limits) > (1 if self.order else 0)
                or any(type(limit) is not int or limit < 1 for limit in limits)
                or self.warn_days is not None and not isinstance(self.warn_days, str)):
            raise ValueError("malformed received kind")


@dataclass(frozen=True)
class DeliveredKind:
    """A kind of document handed to a patient or family whose deliveries the core keeps (#1344).

    ``methods`` is the ordered subset of core ``DELIVERY_METHODS`` this kind currently offers. ``version_setting``
    names the module's own non-null integer setting. Its default must be within
    its bounds, which must lie in 1..2**63-1 (the default range). Zero is reserved for unversioned
    kinds and historical deliveries. For enabled kinds, changing any of ``version_triggers`` increments
    the version once per settings update, even when several kinds share it. An explicit higher
    version in the same update replaces that increment. At the upper bound the whole update fails
    if a bump is needed."""
    label: str
    methods: tuple[str, ...]
    version_setting: str | None = None
    version_triggers: tuple[str, ...] = ()

    def __post_init__(self):
        if (not isinstance(self.label, str) or not self.label
                or not isinstance(self.methods, tuple) or not self.methods
                or any(not isinstance(method, str) or method not in DELIVERY_METHODS for method in self.methods)
                or len(set(self.methods)) != len(self.methods)
                or self.version_setting is not None and not isinstance(self.version_setting, str)
                or not isinstance(self.version_triggers, tuple)
                or any(not isinstance(key, str) or not key for key in self.version_triggers)):
            raise ValueError("malformed delivered kind")


MEETING_FIELD_TYPES = ("text", "textarea", "date", "time", "select", "checkbox")


@dataclass(frozen=True)
class MeetingField:
    """One item a kind of meeting adds to the meeting form; the screen draws it from this declaration alone (#1183).

    A value is text, empty while it is not entered; a ``checkbox`` holds a bool instead. ``options`` are the choices
    of a ``select`` (code -> label), and ``limit`` is the most characters a ``text`` or ``textarea`` takes."""
    key: str
    label: str
    type: str = "text"
    options: dict[str, str] = field(default_factory=dict)
    limit: int | None = None
    required: bool = False

    def __post_init__(self):
        written = self.type in ("text", "textarea")
        if (not isinstance(self.key, str) or not _LIMIT.fullmatch(self.key)
                or not isinstance(self.label, str) or not self.label or self.type not in MEETING_FIELD_TYPES
                or not isinstance(self.options, dict) or bool(self.options) != (self.type == "select")
                or not all(isinstance(part, str) and part for pair in self.options.items() for part in pair)
                or written and (type(self.limit) is not int or not 1 <= self.limit <= 2000)
                or not written and self.limit is not None
                # An unchecked box is an answer, so it cannot be demanded.
                or type(self.required) is not bool or self.required and self.type == "checkbox"):
            raise ValueError("malformed meeting field")


@dataclass(frozen=True)
class MeetingForm:
    """The items one kind of meeting keeps in its module's own table, as ``api.MEETING_FORMS`` (kind -> form).

    ``clean(db, values)`` gets every declared key, already checked against ``fields``, and returns the row to store or
    raises ``InvalidFields`` with keys of ``fields``. ``save_tx(db, meeting_id, row, *, actor)`` stores and audits it
    inside the meeting's own transaction. ``load(db, meeting_ids)`` returns ``{meeting_id: {key: value}}`` with every
    declared key, for the meetings that have a record only. It is also asked while the module is disabled, so it
    answers nothing when the module's table is absent."""
    fields: tuple[MeetingField, ...]
    clean: Callable
    save_tx: Callable
    load: Callable

    def __post_init__(self):
        if (not isinstance(self.fields, tuple) or not self.fields
                or not all(isinstance(item, MeetingField) for item in self.fields)
                or len({item.key for item in self.fields}) != len(self.fields)
                or not all(callable(step) for step in (self.clean, self.save_tx, self.load))):
            raise ValueError("malformed meeting form")

    def described(self):
        """The browser's view of the items."""
        return [{"key": item.key, "label": item.label, "type": item.type, "options": item.options,
                 "limit": item.limit, "required": item.required} for item in self.fields]


# The core's own outlook date: it exists, on the screen too, only while an enabled module declares a received kind.
RECEIVED_OUTLOOK = {"core.received_until": "受け取った文書の期限"}


@dataclass(frozen=True)
class RecordRetention:
    """How long one kind of record is to be kept after it is completed (#1191). It is shown, never acted on.

    ``setting`` names the module's own setting that holds the period in years; ``None`` there means not set.
    ``completed_on(db, patient_ids)`` returns a ``{"record_id", "patient_id", "completed_on"}`` per record, the day
    ``None`` while it is not registered. It is also asked while the module is disabled, so it answers nothing when the
    module's tables are absent."""
    label: str
    setting: str
    completed_on: Callable


@dataclass(frozen=True)
class EvidenceSource:
    """One ledger source of the per-patient evidence search.

    ``rows(db, patient_id, source, start, end, position, *, detail, **provider_params)`` yields keyed rows in a
    total order. The core owns dates, scope, pagination and detail tokens; the module owns what rows mean and receives
    only the extra query fields it names in ``params``."""
    label: str
    rows: Callable
    # Query fields this source alone receives, beside the core's patient, dates, continuation and detail token.
    params: tuple[str, ...] = ()

    def __post_init__(self):
        if (not isinstance(self.label, str) or not self.label or not callable(self.rows)
                or not isinstance(self.params, tuple)
                or any(not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", key)
                       or key in {"patient", "source", "from", "to", "cursor", "detail", "db", "position",
                                "group", "order", "limit", "actor", "scope", "provider_params"}
                       for key in self.params)
                or len(set(self.params)) != len(self.params)):
            raise ValueError("malformed evidence source")


@dataclass(frozen=True)
class VisitCauseTarget:
    """One kind of ledger record a visit may name as its cause.

    The declaring module is the owner in the stored reference. ``validate(db, patient_id, target_id, version, *,
    self_id=None)`` answers whether the target is the patient's current usable record of exactly that version;
    ``version`` is None only for a legacy reference that carried none, and ``self_id`` is the visit being written.
    Cancellation, assignment and every module-specific condition belong to this function."""
    label: str
    kind: str
    causes: tuple[str, ...]
    validate: Callable


@dataclass(frozen=True)
class Module:
    """One occupation module (or the core); every code it declares starts with ``<name>.``.

    ``homecare_module_hooks.ModuleHooks`` lists the optional API calls checked at registry construction.
    ``api.ROUTES`` declares the module's routes under api/hc/<name>/ as a ``ModuleRoutes`` table.
    Without that table the core calls the module's original dispatchers inside the same scope checks:
    ``read(db, route, params, *, registry, mcs_patients, allowed, actor_context, care_events)``,
    ``write(db, op, body, *, actor, registry, staff_id, allowed, care_events)`` (plus ``actor_context`` if accepted).
    A module with a part of the visit sheet provides ``sheet(db, patient_id)``.
    A module that declares ``importers`` also gives ``run_importer(code, ledger_db, homecare_db, registry, *, limit)``.
    ``REPORTS`` on it (a code of ``outputs`` -> homecare_report_contract.Report) are the lists the module adds to the
    core's output (#1177). ``MEETING_FORMS`` (a code of ``meeting_kinds`` -> MeetingForm) are the items its kinds of
    meetings add to the core's (#1183).

    ``statistics`` is the module's part of the statistics screens (#1025): an object with any of ``LABELS``
    (section labels for the office counts), ``office_counts(db)``, ``overview(db, day, month_start, month_end)``
    (``{"patients": {...}, "records": {...}}`` merged into the ledger overview) and ``office_report`` (the dated
    office report's hooks, see office_report_homecare). Each reads only its own tables and answers what it answered
    before when they are absent; its keys keep their historical unprefixed names and may not repeat another's.
    """
    name: str
    label: str
    migrations: Path | None = None
    qualifications: dict[str, str] = field(default_factory=dict)
    roles: dict[str, Role] = field(default_factory=dict)
    visit_kinds: dict[str, str] = field(default_factory=dict)
    # Which visit kinds count toward the month/week tallies of the schedule checks (#646); labels for grouping only.
    visit_counting: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Outlook date kinds the module may return from api.outlook; the core only carries their namespaced codes and labels.
    outlook_kinds: dict[str, str] = field(default_factory=dict)
    # A kind listed here is a clinical record once done: only staff with one of these qualifications record it.
    done_requires: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # A kind listed here may be completed only within the patient's care team: the writer and the visit's staff
    # must each hold a current assignment of one of these roles of this module (#2007). The declaration only ever
    # names roles; it never substitutes another holder when none is assigned, when two would overlap, or when
    # the assignment has ended — such input is refused, never reassigned.
    done_roles: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Forward-compatible declaration slots of the module contract. The core owns their common handling;
    # a module supplies only namespaced codes and labels while the individual feature issues fill in behavior.
    # A notice rule is its label, or {"label", "priority"} when its weight is not the default (homecare_notices).
    notices: dict[str, str | dict[str, str]] = field(default_factory=dict)
    schedule_checks: dict[str, str] = field(default_factory=dict)
    importers: dict[str, str] = field(default_factory=dict)
    suggesters: dict[str, str] = field(default_factory=dict)
    drafters: dict[str, str] = field(default_factory=dict)
    outputs: dict[str, str] = field(default_factory=dict)
    event_kinds: dict[str, str] = field(default_factory=dict)
    # Kinds of meetings linked to a patient (#796); meetings are not visits and never count in visit tallies.
    meeting_kinds: dict[str, str] = field(default_factory=dict)
    # Words in room posts that count as this occupation's own visit reports (#706);
    # posts without them never become suggestions — wrong guesses are worse than none.
    # They speak only for this module's own visit_kinds (Registry.report_words_for).
    report_words: tuple[str, ...] = ()
    # Event kinds during which the staff member cannot leave for a visit.
    unavailable_events: tuple[str, ...] = ()
    system_actors: dict[str, SystemActor] = field(default_factory=dict)
    # The module's tables and their schema-contract classification (#935); the lint is in homecare_schema_contract.
    tables: dict[str, Table] = field(default_factory=dict)
    # The states of the module's records and the changes allowed between them (#934): "<name>.<record>" -> table.
    transitions: dict[str, dict[str, frozenset[str]]] = field(default_factory=dict)
    # The module's system settings (#1017): key -> declaration in the shape homecare_settings documents.
    settings: dict[str, dict] = field(default_factory=dict)
    # Fixed error codes the module's routes raise that the browser may see (#1025). These keep their historical
    # unprefixed strings, so no namespace is required; the registry refuses one declared by two modules.
    errors: frozenset[str] = frozenset()
    # Labels of the module's schedule-check finding kinds (#1025). The kinds keep their historical spelling
    # ``<name>_...`` (findings are stored by it), so this slot is checked for that prefix rather than ``<name>.``.
    check_rules: dict[str, str] = field(default_factory=dict)
    # Typed document kinds the module declares (#1101): a tuple of homecare_document_contract.Schema, every
    # kind namespaced ``<module>.``. The registry loads them into one contract that resolves kinds and versions.
    documents: tuple = ()
    inferences: dict = field(default_factory=dict)
    api: object = None
    statistics: object = None
    # These errands need an explicitly arranged destination. Do not assume the patient's usual address.
    manual_destinations: tuple[str, ...] = ()
    # Keep all existing positional fields stable. The fee rules set the first weekday (date.weekday(), #1342).
    week_first_day: int = 0
    visit_purposes: dict[str, str] = field(default_factory=dict)
    urgent_kinds: tuple[str, ...] = ()
    # Creation only. Existing documents keep their schema and lifecycle after the switch is turned off.
    document_open_settings: dict[str, str] = field(default_factory=dict)
    # How the office report sorts visit_kinds, with urgent_kinds: the routine visits, and the visits a clinical
    # record is expected for. Naming a kind here says nothing about who may record it (done_requires).
    regular_kinds: tuple[str, ...] = ()
    record_kinds: tuple[str, ...] = ()
    # Display names of codes the module's records store: "<name>.<record>.<column>" -> code -> label (#934).
    code_labels: dict[str, dict[str, str]] = field(default_factory=dict)
    # Codes of SHARED_QUALIFICATIONS this occupation employs beside its own ``qualifications`` (#1189).
    shared_qualifications: tuple[str, ...] = ()
    # Tallies the core counts by declaration alone (#1187), apart from the visit_counting groups. The findings of
    # ``<name>.<code>`` have the kind ``<name>_<code>``, which check_rules labels.
    visit_limits: dict[str, CountRule] = field(default_factory=dict)
    # How long each kind of record is to be kept: "<name>.<record>" -> declaration (#1191).
    record_retention: dict[str, RecordRetention] = field(default_factory=dict)
    # Names of the module's audit kinds: a whole kind ("<name>.<record>.<verb>" -> label), and the record a kind is
    # about ("<name>" or "<name>.<record>" -> noun), which homecare_history joins with the common name of the verb.
    audit_kinds: dict[str, str] = field(default_factory=dict)
    audit_nouns: dict[str, str] = field(default_factory=dict)
    # The module's imports use only the patient's rooms staff have confirmed, so the patient page asks for the rest.
    room_confirmation: bool = False
    # Courses of steps the core keeps per patient: "<name>.<workflow>" -> declaration (#1190).
    workflows: dict[str, Workflow] = field(default_factory=dict)
    # Kinds of other offices' visits beside the core's own (homecare_external_visits.KINDS): code -> label (#1179).
    external_visit_kinds: dict[str, str] = field(default_factory=dict)
    # Documents of other offices whose received copies the core keeps: "<name>.<kind>" -> declaration (#1181).
    received_kinds: dict[str, ReceivedKind] = field(default_factory=dict)
    # Documents handed to patients/families whose deliveries the core keeps: "<name>.<kind>" -> declaration (#1344).
    delivered_kinds: dict[str, DeliveredKind] = field(default_factory=dict)
    # What staff contact someone about, with the text for it if any: "<name>.<purpose>" -> declaration (#655).
    contact_purposes: dict[str, contact_texts.ContactPurpose] = field(default_factory=dict)
    # What staff tell a facility or an office about, whose version a confirmation is compared with: code -> label.
    # The versions come from ``api.communication_subjects(db, kind, patient_ids)`` (#1185).
    communication_subjects: dict[str, str] = field(default_factory=dict)
    # Qualifications of the staff who go along (#1188): on a done visit of a kind listed here, each of them holds one.
    companion_requires: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Evaluation corpus and extra report verification rules for the module's inference purposes: code -> InferenceContract.
    inference_contracts: dict[str, inference_contract.InferenceContract] = field(default_factory=dict)
    # Staff-facing display labels for module-specific audited field keys: column_key -> label.
    audit_field_labels: dict[str, str] = field(default_factory=dict)
    # Dated visit-limit / spacing guideline rules contributed to the shared rule-table engine (#1343).
    visit_limit_rules: tuple[visit_limits_engine.Rule, ...] = ()
    http: HttpRoutes = field(default_factory=HttpRoutes)
    # Read-only setup-guide topics owned by this occupation: topic key -> (title, steps).
    # New declaration slots are appended so the existing positional fields keep their meaning.
    setup_topics: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Patient-profile row groups and cross-field checks owned by this occupation (#1991).
    # Rows carry the historical flat storage keys; ownership decides when they are visible and writable.
    profile_rows: tuple[dict, ...] = ()
    profile_checks: tuple[dict, ...] = ()
    # Records a visit may name as its cause. The reference stores the declaring module as owner, so same-numbered
    # records of two occupations never identify the same target.
    visit_cause_targets: tuple[VisitCauseTarget, ...] = ()
    # Ledger originals this occupation offers to the per-patient evidence search. ``records`` and ``prescriptions``
    # are the compatibility keys of existing data; a key with a dot must stay in this module's namespace.
    # ``chat`` is the core's own source.
    evidence_sources: dict[str, EvidenceSource] = field(default_factory=dict)
    # Name of this occupation's optional local-chat HTTP adapter. The declaration is inert data here; the local-chat
    # server imports it only while this module is enabled, so the core never depends on the adapter.
    local_chat_adapter: str | None = None
    # Static screen files this occupation owns, in the shape local_chat_assets.ModuleAssets. The declaration is inert
    # data here for the same reason: the asset server resolves and validates it for one enabled-module configuration.
    local_chat_assets: object = None
    # Lightweight patient-state report items this occupation adopts from MCS source context. The value is inert
    # here; patient aggregation/extraction receives it without importing this module or its screens.
    patient_state: object = None
    # Lightweight unanswered-detection declaration (unanswered_contract.UnansweredModule). Inert here;
    # signal evaluation, re-evaluation and notification display receive it through unanswered_configuration
    # without importing this module or its screens.
    unanswered: object = None
    # Lightweight notification-profession declaration (notify_profession_contract.NotifyProfession).
    # Inert here; the notification surfaces and assignment resolution receive it through
    # notify_profession_configuration without importing this module or its screens.
    notify_profession: object = None
    # Lightweight semantic-rubric declaration (semantic_rubric_contract.SemanticRubric).
    # Inert here; the semantic pipeline receives it through semantic_rubric_configuration
    # without importing this module or its screens.
    semantic_rubric: object = None
    # Visit kinds performed without travelling to the patient's place. They still occupy time,
    # but the patient's saved address is not a travel origin or destination.
    remote_visit_kinds: tuple[str, ...] = ()

    def __post_init__(self):
        if not _NAME.match(self.name):
            raise ValueError(f"bad module name: {self.name}")
        self.http.validate(self.api)
        self.check_audit_names()
        declared = (self.qualifications, self.roles, self.visit_kinds, self.visit_purposes, self.outlook_kinds, self.done_requires,
                    self.notices, self.schedule_checks, self.importers, self.suggesters,
                    self.drafters, self.outputs, self.event_kinds, self.meeting_kinds, self.system_actors,
                    self.settings, self.transitions, self.code_labels, self.visit_counting, self.visit_limits,
                    self.record_retention,
                    self.workflows, self.external_visit_kinds, self.received_kinds, self.delivered_kinds,
                    self.contact_purposes, self.communication_subjects, self.inference_contracts)
        for codes in declared:
            for code in codes:
                if not code.startswith(self.name + "."):
                    raise ValueError(f"{self.name} declares a code outside its namespace: {code}")
        for code in self.unavailable_events:
            if not code.startswith(self.name + "."):
                raise ValueError(f"{self.name} declares a code outside its namespace: {code}")
        if type(self.week_first_day) is not int or not 0 <= self.week_first_day <= 6:
            raise ValueError(f"{self.name} declares a week that starts on no weekday")
        if not set(self.manual_destinations) <= set(self.visit_kinds):
            raise ValueError("unknown manual destination kind")
        if not set(self.remote_visit_kinds) <= set(self.visit_kinds):
            raise ValueError("unknown remote visit kind")
        if any(not code.startswith(self.name + ".") for code in self.remote_visit_kinds):
            raise ValueError(f"{self.name} declares a remote visit kind outside its namespace")
        if not set(self.unavailable_events) <= set(self.event_kinds):
            raise ValueError(f"{self.name} marks an event kind it does not declare as unavailable")
        if any(not actor.kinds for actor in self.system_actors.values()):
            raise ValueError(f"{self.name} declares a system actor that may write nothing")
        if not set(self.urgent_kinds) <= set(self.visit_kinds):
            raise ValueError(f"{self.name} marks an undeclared kind as urgent")
        if not {*self.regular_kinds, *self.record_kinds} <= set(self.visit_kinds):
            raise ValueError(f"{self.name} classifies a visit kind it does not declare")
        if set(self.regular_kinds) & set(self.urgent_kinds):
            raise ValueError(f"{self.name} marks a kind as both regular and urgent")
        if not {*self.done_requires, *self.companion_requires} <= set(self.visit_kinds):
            raise ValueError(f"{self.name} restricts a visit kind it does not declare")
        if not set(self.done_roles) <= set(self.visit_kinds):
            raise ValueError(f"{self.name} restricts a visit kind it does not declare")
        if any(not isinstance(roles, tuple) or not roles or not set(roles) <= set(self.roles)
               for roles in self.done_roles.values()):
            raise ValueError(f"{self.name} requires a care-team role it does not declare")
        if (not isinstance(self.shared_qualifications, tuple)
                or not set(self.shared_qualifications) <= set(SHARED_QUALIFICATIONS)):
            raise ValueError(f"{self.name} uses an unknown shared qualification")
        for kinds in self.visit_counting.values():
            if not set(kinds) <= set(self.visit_kinds):
                raise ValueError(f"{self.name} counts a visit kind it does not declare")
        for code, rule in self.visit_limits.items():
            if not isinstance(rule, CountRule) or not _LIMIT.fullmatch(code.removeprefix(self.name + ".")):
                raise ValueError(f"{self.name} declares a malformed visit limit: {code}")
            if not set(rule.kinds) <= set(self.visit_kinds):
                raise ValueError(f"{self.name} counts a visit kind it does not declare")
            if rule.limit is not None and code.replace(".", "_") not in self.check_rules:
                raise ValueError(f"{self.name} declares a limit without its check_rules label: {code}")
        if any(not isinstance(spec, dict) or not {"label", "type", "default"} <= set(spec)
               for spec in self.settings.values()):
            raise ValueError(f"{self.name} declares a setting without label, type and default")
        if (not isinstance(self.profile_rows, (tuple, list))
                or any(not homecare_profile_fields.valid_contribution(contribution) for contribution in self.profile_rows)
                or len({spec["key"] for contribution in self.profile_rows for row in contribution["rows"] for spec in row})
                   != sum(len(row) for contribution in self.profile_rows for row in contribution["rows"])):
            raise ValueError(f"{self.name} declares malformed patient profile rows")
        object.__setattr__(self, "profile_rows", tuple(self.profile_rows))
        if (not isinstance(self.profile_checks, (tuple, list))
                or any(not homecare_profile_fields.valid_check(check) for check in self.profile_checks)):
            raise ValueError(f"{self.name} declares malformed patient profile checks")
        own_profile_keys = {spec["key"] for contribution in self.profile_rows for row in contribution["rows"] for spec in row}
        if any(homecare_profile_fields.check_keys(check) - (set(homecare_profile_fields.FIELDS) | own_profile_keys)
               for check in self.profile_checks):
            raise ValueError(f"{self.name} declares a patient profile check outside its ownership")
        object.__setattr__(self, "profile_checks", tuple(self.profile_checks))
        for key, topic in self.setup_topics.items():
            if (not _GUIDE_TOPIC.fullmatch(key) or not (key == self.name or key.startswith(self.name + "-"))
                    or not isinstance(topic, tuple) or len(topic) != 2
                    or any(not isinstance(part, str) or not part for part in topic)):
                raise ValueError(f"{self.name} declares a malformed setup guide topic: {key}")
        for kind, retention in self.record_retention.items():
            if (not isinstance(retention, RecordRetention) or not isinstance(retention.label, str) or not retention.label
                    or not isinstance(retention.setting, str) or not callable(retention.completed_on)):
                raise ValueError(f"{self.name} declares a malformed record retention: {kind}")
            period = self.settings.get(retention.setting, {})
            low, high = period.get("min"), period.get("max")
            if (period.get("type") != "int" or period.get("nullable") is not True
                    or type(low) is not int or type(high) is not int or not 1 <= low <= high <= 100):
                raise ValueError(f"{self.name} requires its own setting of 1 to 100 years that may be unset: {kind}")
        if not all(homecare_states.well_formed(table) for table in self.transitions.values()):
            raise ValueError(f"{self.name} declares a malformed state table")
        for kind, flow in self.workflows.items():
            # A finding of the schedule checks is named by the kind, in a part of up to 32 characters.
            if (not isinstance(flow, Workflow) or not _LIMIT.fullmatch(kind.removeprefix(self.name + "."))
                    or len(kind) > 32):
                raise ValueError(f"{self.name} declares a malformed workflow: {kind}")
            if kind in self.transitions:
                raise ValueError(f"{self.name} declares the states of a workflow twice: {kind}")
        for kind, received in self.received_kinds.items():
            if not isinstance(received, ReceivedKind) or not _LIMIT.fullmatch(kind.removeprefix(self.name + ".")):
                raise ValueError(f"{self.name} declares a malformed received kind: {kind}")
            if received.warn_days is None:
                continue
            warning = self.settings.get(received.warn_days, {})
            low, high = warning.get("min"), warning.get("max")
            if (warning.get("type") != "int" or type(low) is not int or type(high) is not int
                    or not 0 <= low <= high <= 366):
                raise ValueError(f"{self.name} requires its own setting of 0 to 366 days for the warning: {kind}")
        if (self.local_chat_adapter is not None
                and (not isinstance(self.local_chat_adapter, str)
                     or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", self.local_chat_adapter))):
            raise ValueError(f"{self.name} declares a malformed local-chat adapter")
        for key, source in self.evidence_sources.items():
            namespaced = key.startswith(self.name + ".") and key.count(".") == 1
            legacy = key in {"records", "prescriptions"}
            if (key == "chat" or not isinstance(source, EvidenceSource) or not (namespaced or legacy)
                    or not re.fullmatch(r"[a-z][a-z0-9_]{0,30}(?:\.[a-z][a-z0-9_]{0,30})?", key)):
                raise ValueError(f"{self.name} declares a malformed evidence source: {key}")
        for kind, delivered in self.delivered_kinds.items():
            if not isinstance(delivered, DeliveredKind) or not _LIMIT.fullmatch(kind.removeprefix(self.name + ".")):
                raise ValueError(f"{self.name} declares a malformed delivered kind: {kind}")
            if delivered.version_setting is None:
                continue
            ver_spec = self.settings.get(delivered.version_setting, {})
            low, default, high = ver_spec.get("min", 1), ver_spec.get("default"), ver_spec.get("max", 2**63 - 1)
            if (ver_spec.get("type") != "int" or ver_spec.get("nullable", False) is not False
                    or any(type(v) is not int for v in (low, default, high))
                    or not 1 <= low <= default <= high < 2**63):
                raise ValueError(f"{self.name} requires its own integer setting for template version: {kind}")
        if any(not isinstance(purpose, contact_texts.ContactPurpose) or len(code) > 60
               for code, purpose in self.contact_purposes.items()):
            raise ValueError(f"{self.name} declares a malformed contact purpose")
        if any(not isinstance(label, str) or not label or len(code) > 60
               for code, label in self.communication_subjects.items()):
            raise ValueError(f"{self.name} declares a malformed communication subject")
        if any(not rule.startswith(self.name + "_") for rule in self.check_rules):
            raise ValueError(f"{self.name} declares a schedule-check kind outside its namespace")
        if isinstance(self.errors, str) or any(not isinstance(code, str) or not _ERROR.match(code) for code in self.errors):
            raise ValueError(f"{self.name} declares a malformed error code")
        if not isinstance(self.documents, (tuple, list)):
            raise ValueError(f"{self.name} requires a sequence of document schemas")
        object.__setattr__(self, "documents", tuple(self.documents))
        for schema in self.documents:
            if not isinstance(schema, document_contract.Schema):
                raise ValueError(f"{self.name} declares a document that is not a schema")
            if not isinstance(schema.kind, str) or not schema.kind.startswith(self.name + "."):
                raise ValueError(f"{self.name} declares a document kind outside its namespace: {schema.kind}")
        if not isinstance(self.document_open_settings, dict):
            raise ValueError(f"{self.name} requires a mapping of document opening settings")
        for kind, key in self.document_open_settings.items():
            if (kind not in {schema.kind for schema in self.documents} or not isinstance(key, str)
                    or self.settings.get(key, {}).get("type") != "bool"):
                raise ValueError(f"{self.name} requires its own document kind and boolean opening setting")
        if not isinstance(self.inference_contracts, dict) or any(
                not isinstance(spec, inference_contract.InferenceContract)
                for spec in self.inference_contracts.values()):
            raise ValueError(f"{self.name} declares a malformed inference contract")
        if not isinstance(self.audit_field_labels, dict) or any(
                not isinstance(key, str) or not _ERROR.fullmatch(key) or not isinstance(label, str) or not label
                for key, label in self.audit_field_labels.items()):
            raise ValueError(f"{self.name} declares a malformed audit field label")
        if not isinstance(self.visit_limit_rules, (tuple, list)):
            raise ValueError(f"{self.name} requires a sequence of visit limit rules")
        object.__setattr__(self, "visit_limit_rules", tuple(self.visit_limit_rules))
        seen_rules = set()
        for rule in self.visit_limit_rules:
            if not isinstance(rule, visit_limits_engine.Rule):
                raise ValueError(f"{self.name} declares a malformed visit limit rule")
            if rule.group and not rule.group.startswith(self.name + "."):
                raise ValueError(f"{self.name} declares a visit limit rule group outside its namespace: {rule.group}")
            slot = (rule.group, rule.unit, rule.coverage, rule.exception, rule.count_unit, rule.since)
            if slot in seen_rules:
                raise ValueError(f"{self.name} declares a duplicate dated visit limit rule: {rule.name}")
            if rule.unit == "staff" and rule.group not in self.visit_counting:
                raise ValueError(f"{self.name} declares a staff weekly limit without its counting group: {rule.group}")
            seen_rules.add(slot)
        if not isinstance(self.visit_cause_targets, (tuple, list)):
            raise ValueError(f"{self.name} requires a sequence of visit cause targets")
        object.__setattr__(self, "visit_cause_targets", tuple(self.visit_cause_targets))
        kinds = [target.kind for target in self.visit_cause_targets if isinstance(target, VisitCauseTarget)]
        if len(set(kinds)) != len(kinds):
            raise ValueError(f"{self.name} declares a visit cause target kind twice")
        for target in self.visit_cause_targets:
            malformed = (not isinstance(target, VisitCauseTarget) or not isinstance(target.label, str) or not target.label
                         or not _LIMIT.fullmatch(target.kind) or not isinstance(target.causes, tuple) or not target.causes
                         or not set(target.causes) <= set(VISIT_CAUSES) or not callable(target.validate))
            if malformed:
                raise ValueError(f"{self.name} declares a malformed visit cause target")
            try:
                signature(target.validate).bind(None, None, None, None, self_id=None)
            except (TypeError, ValueError) as error:
                raise ValueError(f"{self.name} declares an invalid visit cause target validation") from error

    def check_audit_names(self):
        """Only a noun for the entire occupation may omit the dot and record name."""
        kinds = self.audit_kinds.keys() | (self.audit_nouns.keys() - {self.name})
        if any(not isinstance(kind, str) or not kind.startswith(self.name + ".") for kind in kinds):
            raise ValueError(f"{self.name} declares an audit kind outside its namespace")

    def employed_qualifications(self):
        """The qualifications this module's staff may hold: its own, then the shared ones it declares."""
        return {**self.qualifications, **{code: SHARED_QUALIFICATIONS[code] for code in self.shared_qualifications}}


CONFERENCES = {"core.discharge_conference": "退院前カンファレンス", "core.care_team_meeting": "サービス担当者会議",
               "core.death_conference": "デスカンファレンス"}


def _core_visit_cause_target(db, patient_id, target_id, version, *, self_id=None):
    """The visit the core itself owns as a cause target, with assignment and cancellation fixed by its version."""
    if self_id == target_id:
        return False
    row = db.execute("SELECT version,status FROM visits WHERE visit_id=? AND patient_id=?",
                     (target_id, patient_id)).fetchone()
    return (row is not None and row["version"] == version and row["status"] != "cancelled")


CORE = Module("core", "共通", Path(__file__).resolve().parent / "migrations",
              qualifications={"core.clerk": "事務", "core.other": "その他"},
              visit_purposes={"core.purpose.other": "その他"},
              visit_kinds={"core.other": "その他の訪問"},
              event_kinds={"core.leave": "休み", "core.meeting": "会議", **CONFERENCES,
                           "core.training": "研修", "core.other": "その他"},
              meeting_kinds=CONFERENCES,
              unavailable_events=("core.leave", "core.meeting", "core.training", *CONFERENCES),
              system_actors={"core.import": SystemActor("取込", ("import.",)),
                             "core.suggestions": SystemActor("候補の作成", ("suggestion.",)),
                             "core.transcription": SystemActor("訪問会話の文字起こし", ("transcription.state", "audio.diarization.save")),
                             "core.audio_retention": SystemActor("録音の保存期限",
                                                                 ("audio.delete", "audio.purged", "audio.diarization.", "settings.update"))},
              tables=CORE_TABLES, transitions=homecare_states.CORE, settings=CORE_SCHEMA,
              inferences={meeting_summary.CODE: meeting_summary.PURPOSE},
              inference_contracts={meeting_summary.CODE: inference_contract.InferenceContract(
                  corpus=("homecare_meeting_summary_cases.json",
                          "6ba461c478bf59a2addab183796b45ad8611694091dce0275f6dd65b37f78754"),
                  split_cases=True, extra_fields=frozenset({"retention"}),
                  validate_report=inference_contract.retention_reported,
                  check_level=inference_contract.retention_met)},
              code_labels={"core.visit.status": homecare_states.VISIT_LABELS},
              contact_purposes=contact_texts.CORE_PURPOSES,
              visit_cause_targets=(VisitCauseTarget(
                  "訪問", "visit", tuple(cause for cause in VISIT_CAUSES if cause != "core.cause.mcs_post"),
                  _core_visit_cause_target),))

inference_contract.register_contracts(CORE.inference_contracts)


def _is_drafter(drafter):
    """A document drafter's shape: a tuple of evidence readers (each has a code and can observe a row), the two
    steps, and ``candidates`` and ``header`` only as callables."""
    sources = getattr(drafter, "sources", None)
    return (isinstance(sources, tuple)
            and all(isinstance(getattr(source, "code", None), str) and callable(getattr(source, "observe", None))
                    for source in sources)
            and all(callable(getattr(drafter, step, None)) for step in ("collect", "compose"))
            and all(getattr(drafter, step, None) is None or callable(getattr(drafter, step))
                    for step in ("candidates", "header")))


# What a visit is called when no shipped module names its kind: the internal code never reaches a screen or a print.
UNNAMED_VISIT = "訪問"


class Registry:
    """The core plus the modules enabled on this installation, core first.

    ``bundled`` are the modules this code ships whether enabled or not; their setting declarations stay known so a
    disabled module's key answers ``module_disabled`` and its past changes keep their labels. A registry built
    without them knows only the declarations of the modules it was given."""

    def __init__(self, modules, *, bundled=()):
        names = [module.name for module in modules]
        if len(set(names)) != len(names) or CORE.name in names:
            raise ValueError("duplicate or reserved module")
        self.modules = (CORE, *modules)
        # The shared visit kind has no module prefix. Its tasks need a single active owner.
        if sum(bool(getattr(getattr(module.api, "visit_tasks", None), "INCLUDE_CORE_OTHER", False))
               for module in modules) > 1:
            raise ValueError("two modules own tasks for core.other")
        known = {module.name: module for module in (*bundled, *self.modules)}
        self.bundled = (*self.modules, *(module for name, module in known.items() if name not in {CORE.name, *names}))
        profile_owners = {key: CORE.name for key in homecare_profile_fields.FIELDS}
        for module in self.bundled:
            if module is CORE:
                continue
            for contribution in module.profile_rows:
                for row in contribution["rows"]:
                    for spec in row:
                        owner = profile_owners.setdefault(spec["key"], module.name)
                        if owner != module.name:
                            raise ValueError(f"duplicate profile field: {spec['key']}")
        for module in self.bundled:
            if module is CORE:
                continue
            # Mutable declarations may have changed since Module construction. A disabled module's
            # labels also reach history, so the namespace check applies to every bundled module.
            module.check_audit_names()
            routes = homecare_registry.module_routes(module.api)
            if any(entry.get("subject") == "self" for entry in (routes.reads or {}).values()):
                raise ValueError(f"{module.name} declares a core-only read subject: self")
            homecare_module_hooks.validate(module)
        errors = [code for module in self.bundled for code in module.errors]
        if len(set(errors)) != len(errors):
            raise ValueError("an error code is declared by two modules")
        self.errors = frozenset(code for module in self.modules for code in module.errors)
        # What staff may be given now, and the names of everything they may still hold from a disabled module.
        self.qualifications = {code: label for module in self.modules
                               for code, label in module.employed_qualifications().items()}
        self.qualification_labels = {code: label for module in self.bundled
                                     for code, label in module.employed_qualifications().items()}
        if len(set(self.qualification_labels.values())) != len(self.qualification_labels):
            raise ValueError("two qualifications have the same label")
        self.roles = {code: role for module in self.modules for code, role in module.roles.items()}
        # Occupation kinds first so a new visit defaults to one; the core's catch-all comes last.
        self.visit_kinds = {code: label for module in (*modules, CORE) for code, label in module.visit_kinds.items()}
        # Only ``visit_kinds`` may be chosen, checked and counted; a past visit keeps the name of a disabled module's kind.
        self.visit_kind_labels = {k: v for m in self.bundled for k, v in m.visit_kinds.items()}
        self.visit_purposes = {k: v for m in (*modules, CORE) for k, v in m.visit_purposes.items()}
        # The audit log outlives a module's being enabled, so its names come from every shipped module.
        self.audit_kinds = {kind: label for module in self.bundled for kind, label in module.audit_kinds.items()}
        self.audit_nouns = {code: noun for module in self.bundled for code, noun in module.audit_nouns.items()}
        # Column names are local to the module that wrote the event. For callers without an event,
        # keep only labels on which all declarations of that column agree.
        self.audit_field_labels_by_module = {m.name: dict(m.audit_field_labels) for m in self.bundled}
        field_labels = {}
        for fields in self.audit_field_labels_by_module.values():
            for key, label in fields.items():
                field_labels.setdefault(key, set()).add(label)
        self.audit_field_labels = {key: next(iter(labels)) for key, labels in field_labels.items() if len(labels) == 1}
        self.visit_limit_rules = {module.name: module.visit_limit_rules
                                  for module in self.modules if module.visit_limit_rules}
        self.known_visit_limit_rules = {module.name: module.visit_limit_rules
                                        for module in self.bundled if module.visit_limit_rules}
        self.dated_ops = frozenset(
            f"{module.name}/{op}" for module in self.modules
            for op, entry in getattr(module.api, "WRITES", {}).items() if entry.get("dated_request_key"))
        self.purpose_labels = {k: v for m in self.bundled for k, v in m.visit_purposes.items()}
        # Only what modules declare; homecare_external_visits.kinds and .labels put the core's own kinds before these.
        self.external_visit_kinds = {k: v for m in self.modules for k, v in m.external_visit_kinds.items()}
        self.external_visit_labels = {k: v for m in self.bundled for k, v in m.external_visit_kinds.items()}
        # The occupation's own purposes first; a past contact keeps the name of a disabled module's purpose.
        self.contact_purposes = {k: v for m in (*modules, CORE) for k, v in m.contact_purposes.items()}
        self.known_contact_purposes = {k: v for m in self.bundled for k, v in m.contact_purposes.items()}
        self.urgent_kinds = {k for m in self.bundled for k in m.urgent_kinds}
        # Even when a module is disabled, its old visits must never fall back to an unconfirmed address.
        self.manual_destinations = {kind for module in self.bundled for kind in module.manual_destinations}
        self.remote_visit_kinds = {kind for module in self.bundled for kind in module.remote_visit_kinds}
        self.done_requires = {kind: codes for module in self.modules for kind, codes in module.done_requires.items()}
        self.companion_requires = {kind: codes for module in self.modules
                                   for kind, codes in module.companion_requires.items()}
        # An old visit keeps its qualification rules even when its module no longer offers new visits.
        self.known_done_requires = {kind: codes for m in self.bundled for kind, codes in m.done_requires.items()}
        # A completed visit keeps its team-scope rules even when its module no longer offers new visits.
        self.known_done_roles = {kind: roles for m in self.bundled for kind, roles in m.done_roles.items()}
        self.known_companion_requires = {kind: codes for m in self.bundled for kind, codes in m.companion_requires.items()}
        for slot in ("outlook_kinds", "notices", "schedule_checks", "importers", "suggesters", "drafters", "outputs",
                     "event_kinds", "meeting_kinds", "system_actors", "check_rules",
                     "transitions", "code_labels"):
            setattr(self, slot, {code: value for module in self.modules for code, value in getattr(module, slot).items()})
        # A workflow is started and advanced only while its module is enabled; what is stored stays readable.
        self.workflows = {kind: flow for module in self.modules for kind, flow in module.workflows.items()}
        self.known_workflows = {kind: flow for module in self.bundled for kind, flow in module.workflows.items()}
        self.transitions.update((kind, flow.transitions) for kind, flow in self.workflows.items())
        # The same for a received document: recorded only while its module is enabled, readable afterwards.
        self.received_kinds = {kind: value for module in self.modules for kind, value in module.received_kinds.items()}
        self.known_received_kinds = {kind: value for module in self.bundled
                                     for kind, value in module.received_kinds.items()}
        if self.received_kinds:
            self.outlook_kinds.update(RECEIVED_OUTLOOK)
        # Delivered documents (#1344): recorded while the module is enabled, readable afterwards.
        self.delivered_kinds = {kind: value for module in self.modules for kind, value in module.delivered_kinds.items()}
        self.known_delivered_kinds = {kind: value for module in self.bundled
                                      for kind, value in module.delivered_kinds.items()}
        # A cause target may be chosen while its owner is enabled; history keeps the label afterwards.
        self.visit_cause_targets = {f"{module.name}/{target.kind}": target
                                    for module in self.modules for target in module.visit_cause_targets}
        self.known_visit_cause_targets = {f"{module.name}/{target.kind}": target
                                          for module in self.bundled for target in module.visit_cause_targets}
        known_evidence = {}
        for module in self.bundled:
            for key, source in module.evidence_sources.items():
                if key in known_evidence:
                    raise ValueError(f"an evidence source is declared by two modules: {key}")
                known_evidence[key] = source
        self.known_evidence_sources = known_evidence
        self.evidence_sources = {key: source for module in self.modules for key, source in module.evidence_sources.items()}
        # Told only while its module is enabled, named afterwards as well.
        self.communication_subjects = {k: v for m in self.modules for k, v in m.communication_subjects.items()}
        self.known_communication_subjects = {k: v for m in self.bundled for k, v in m.communication_subjects.items()}
        if any(module.communication_subjects and not callable(getattr(module.api, "communication_subjects", None))
               for module in self.modules):
            raise ValueError("a module declares communication subjects without api.communication_subjects")
        # The derive stage runs an enabled module's importers through its api (#1019).
        if any(module.importers and not callable(getattr(module.api, "run_importer", None)) for module in self.modules):
            raise ValueError("a module declares importers without api.run_importer")
        self.report_words = tuple(word for module in self.modules for word in module.report_words)
        self._report_words = {kind: module.report_words for module in modules for kind in module.visit_kinds}
        self.unavailable_events = {code for module in self.modules for code in module.unavailable_events}
        for module in self.modules:
            employed = {*CORE.qualifications, *module.employed_qualifications()}
            for codes in (*(role.requires for role in module.roles.values()), *module.done_requires.values(),
                          *module.companion_requires.values(),
                          *(codes for flow in module.workflows.values() for codes in flow.requires.values())):
                if not set(codes) <= employed:
                    raise ValueError("a role, visit kind or workflow requires an unknown qualification")
        # Typed document declarations (#1101): one contract for every module this edition ships, so a confirmed
        # document keeps its reading even when its module is later disabled — disabling never deletes data.
        # Confirmation may name only a qualification or role some bundled module declares.
        self.document_contract = document_contract.Contract(
            [schema for module in self.bundled for schema in module.documents])
        known_roles = {code for module in self.bundled for code in module.roles}
        for module in self.bundled:
            for schema in module.documents:
                if schema.confirmation.qualification and schema.confirmation.qualification not in self.qualification_labels:
                    raise ValueError(f"{schema.kind} confirms with an unknown qualification")
                if schema.confirmation.role and schema.confirmation.role not in known_roles:
                    raise ValueError(f"{schema.kind} confirms with an unknown role")
                for declared in schema.fields:
                    if declared.qualification and declared.qualification not in self.qualification_labels:
                        raise ValueError(f"{schema.kind} requires an unknown qualification for {declared.item}")
        # The drafters behind those kinds (#1104): checked for every bundled module, used only while it is enabled.
        purposes = {module.name: inference_contract.declarations(module) for module in self.bundled}
        for module in self.bundled:
            for kind, drafter in self._drafters_of(module).items():
                if kind not in {schema.kind for schema in module.documents} or kind not in module.drafters:
                    raise ValueError(f"{module.name} drafts a kind it does not declare in documents and drafters")
                if not _is_drafter(drafter):
                    raise ValueError(f"{kind} has a malformed drafter: sources, collect and compose are required")
                code = getattr(drafter, "candidate_purpose", None)
                if code is not None and (not isinstance(code, str) or code not in purposes[module.name]
                                         or not callable(getattr(drafter, "candidates", None))):
                    raise ValueError(f"{kind} requires its own module's inference purpose and candidate function")
        for module in self.bundled:
            for code in module.inference_contracts:
                if code not in purposes[module.name]:
                    raise ValueError(f"{module.name} declares an inference contract for an unknown purpose: {code}")
        self.inferences = {code: p for module in self.modules for code, p in purposes[module.name].items()}
        self.inference_contracts = {code: spec for module in self.modules
                                    for code, spec in module.inference_contracts.items()}
        self.known_inference_contracts = {code: spec for module in self.bundled
                                          for code, spec in module.inference_contracts.items()}
        self.document_drafters = {kind: drafter for module in self.modules
                                  for kind, drafter in self._drafters_of(module).items()}
        self.document_reviews = {}
        for module in self.bundled:
            reviews = getattr(module.api, "DOCUMENT_REVIEWS", {})
            if not isinstance(reviews, dict):
                raise ValueError(f"{module.name} requires a dict of document reviews")
            for kind, provider in reviews.items():
                if kind not in {schema.kind for schema in module.documents} or not callable(provider):
                    raise ValueError(f"{module.name} requires a review function for its own document kind")
                if module in self.modules:
                    self.document_reviews[kind] = provider
        # The reports the core prints and saves for a module (#1177). A report is offered only while its module is
        # enabled; its name and columns stay known, because the output history outlives that.
        self.reports, self.known_reports = {}, {}
        for module in self.bundled:
            reports = getattr(module.api, "REPORTS", {})
            if not isinstance(reports, dict):
                raise ValueError(f"{module.name} requires a dict of reports")
            for code, report in reports.items():
                # ``outputs`` already refused a code outside the namespace, so no report can replace another's.
                # The output record holds a code of up to 60 characters.
                if (not isinstance(report, Report) or code not in module.outputs or len(code) > 60
                        or report.label != module.outputs[code]):
                    raise ValueError(f"{module.name} contributes a report that its outputs do not declare: {code}")
                self.known_reports[code] = report
                if module in self.modules:
                    self.reports[code] = report
        # The items a module's kinds of meetings add (#1183). They are shown and written only while the module is
        # enabled; the forms stay known, because a meeting that has such a record must keep its kind.
        self.meeting_forms, self.known_meeting_forms = {}, {}
        for module in self.bundled:
            forms = getattr(module.api, "MEETING_FORMS", {})
            if not isinstance(forms, dict):
                raise ValueError(f"{module.name} requires a dict of meeting forms")
            for kind, form in forms.items():
                if not isinstance(form, MeetingForm) or kind not in module.meeting_kinds:
                    raise ValueError(f"{module.name} contributes a form its meeting_kinds do not declare: {kind}")
                self.known_meeting_forms[kind] = form
                if module in self.modules:
                    self.meeting_forms[kind] = form
        # The checks a field may name for its candidates (#1105): the core's and its own module's, nothing else.
        for module in self.bundled:
            self._refuse_bad_checks(module)
        self.document_checks = {**document_checks.CORE_CHECKS, **{
            name: check for module in self.modules for name, check in self._checks_of(module).items()}}

    @staticmethod
    def _drafters_of(module):
        return getattr(module.api, "DRAFTERS", None) or {}

    @staticmethod
    def _checks_of(module):
        declared = getattr(module.api, "DOCUMENT_CHECKS", None)
        return {} if declared is None else declared

    def _refuse_bad_checks(self, module):
        """Refuse a malformed check of the module, and a schema of it that names a check nobody registered."""
        own = self._checks_of(module)
        if not isinstance(own, dict):
            raise ValueError(f"{module.name} requires a dict of document checks")
        for name, check in own.items():
            # 項目が挙げられる名前（<module>.<name>）だけを登録できる。形の違う名前は、どの項目からも呼べない。
            if not document_contract.is_qualified_name(name) or not name.startswith(module.name + "."):
                raise ValueError(f"{module.name} declares a document check that is not a name in its namespace: {name}")
            if not callable(check):
                raise ValueError(f"{name} is not a callable document check")
        for schema in module.documents:
            for name in (name for declared in schema.fields for name in declared.checks):
                if name not in document_checks.CORE_CHECKS and name not in own:
                    raise ValueError(f"{schema.kind} names an unregistered check: {name}")

    def visit_kind_label(self, kind):
        """The name to show for a stored visit's kind, enabled or not."""
        return self.visit_kind_labels.get(kind, UNNAMED_VISIT)

    def report_words_for(self, kind):
        """The words that make a room post a report of a visit of ``kind``: its own module's, never another's.

        An empty tuple means no post can be read as one: the module declares no words, or is not enabled. A core
        kind belongs to no occupation, so every module's words count; ``None`` means there are none to ask for."""
        if kind in CORE.visit_kinds:
            return self.report_words or None
        return self._report_words.get(kind, ())

    def document_schema(self, kind, version):
        """The schema for writing a document: known to the contract and declared by an enabled module."""
        schema = self.document_contract.schema(kind, version)
        if not any(schema is declared for module in self.modules for declared in module.documents):
            raise ValueError("module_disabled")
        return schema

    @staticmethod
    def _report_names(report):
        return {"label": report.label, "fieldsets": {name: list(columns) for name, columns in report.fieldsets.items()}}

    @staticmethod
    def _cause_targets_described(targets):
        return {key: {"label": target.label, "causes": list(target.causes)} for key, target in targets.items()}

    def describe(self):
        """The browser's view of the enabled modules, their qualifications and roles."""
        # Like the two report keys, present only when some module declares it: the screen then asks for the periods.
        retention = {kind: declared.label for module in self.bundled for kind, declared in module.record_retention.items()}
        return {"modules": [{"name": module.name, "label": module.label} for module in self.modules],
                "qualifications": self.qualifications, "qualification_labels": self.qualification_labels,
                "roles": {code: {"label": role.label, "requires": list(role.requires), "single": role.single}
                          for code, role in self.roles.items()},
                "visit_purposes": self.visit_purposes, "purpose_labels": self.purpose_labels,
                "urgent_kinds": sorted(self.urgent_kinds), "visit_causes": VISIT_CAUSES,
                "visit_cause_targets": self._cause_targets_described(self.visit_cause_targets),
                **({"known_visit_cause_targets": self._cause_targets_described(self.known_visit_cause_targets)}
                   if self.known_visit_cause_targets.keys() - self.visit_cause_targets.keys() else {}),
                "visit_kinds": self.visit_kinds,
                # Present only when a disabled module's visits may still need a name; they cannot be chosen.
                **({"visit_kind_labels": self.visit_kind_labels} if self.visit_kind_labels.keys() - self.visit_kinds.keys()
                   else {}),
                "manual_destinations": sorted(self.manual_destinations.intersection(self.visit_kinds)),
                "done_requires": {kind: list(codes) for kind, codes in self.done_requires.items()},
                # Stored visits keep their qualification rules without making disabled kinds selectable.
                **({"known_done_requires": {kind: list(codes) for kind, codes in self.known_done_requires.items()}}
                   if self.known_done_requires.keys() - self.done_requires.keys() else {}),
                **({"evidence_sources": {key: source.label for key, source in self.evidence_sources.items()}}
                   if self.evidence_sources else {}),
                "outlook_kinds": self.outlook_kinds,
                "notices": self.notices,
                "schedule_checks": self.schedule_checks,
                "importers": self.importers,
                "suggesters": self.suggesters,
                "drafters": self.drafters,
                "outputs": self.outputs,
                # Present only when a module contributes a report, so an installation without one reads as before.
                **({"reports": {code: {**self._report_names(report), "formats": list(report.formats),
                                       "expects_visits": report.expects_visits}
                                for code, report in self.reports.items()}} if self.reports else {}),
                **({"known_reports": {code: self._report_names(report) for code, report in self.known_reports.items()}}
                   if self.known_reports else {}),
                **({"record_retention": retention} if retention else {}),
                **({"workflows": {kind: flow.label for kind, flow in self.known_workflows.items()}}
                   if self.known_workflows else {}),
                **({"received_kinds": {kind: value.label for kind, value in self.known_received_kinds.items()}}
                   if self.known_received_kinds else {}),
                **({"delivered_kinds": {kind: value.label for kind, value in self.known_delivered_kinds.items()}}
                   if self.known_delivered_kinds else {}),
                **({"delivered_methods": {kind: {code: DELIVERY_METHODS[code] for code in value.methods}
                                          for kind, value in self.delivered_kinds.items()}}
                   if self.delivered_kinds else {}),
                "contact_purposes": contact_texts.described(self.contact_purposes),
                "event_kinds": self.event_kinds,
                "meeting_kinds": self.meeting_kinds,
                **({"meeting_forms": {kind: form.described() for kind, form in self.meeting_forms.items()}}
                   if self.meeting_forms else {}),
                "check_rules": self.check_rules,
                "transitions": {record: homecare_states.described(table) for record, table in self.transitions.items()},
                "record_actions": homecare_states.record_actions(),
                "code_labels": self.code_labels,
                "documents": self._document_kinds(),
                "document_subjects": self._document_subjects(),
                "unavailable_events": sorted(self.unavailable_events)}

    def _document_kinds(self):
        """The enabled modules' document kinds and the versions each may be written at, for the browser."""
        kinds = {}
        for module in self.modules:
            for schema in module.documents:
                kinds.setdefault(schema.kind, set()).add(schema.version)
        return {kind: sorted(versions) for kind, versions in sorted(kinds.items())}

    def _document_subjects(self):
        """What each of those kinds is about, as its newest version declares it: the version a new document uses."""
        newest = {}
        for schema in sorted((schema for module in self.modules for schema in module.documents),
                             key=lambda schema: (schema.kind, schema.version)):
            newest[schema.kind] = list(schema.subjects)
        return newest

    def system_actor(self, code, kind):
        """The label of a declared non-human actor whose declaration covers ``kind``; nothing else may write it."""
        actor = self.system_actors.get(code) if isinstance(code, str) else None
        if actor is None or not actor.writes(kind):
            raise ValueError("unknown_system_actor")
        return actor.label

    def applicable_visit_limit(self, module_name, period, day, *, coverage="", exception=False, group="",
                               count_unit=None):
        """Resolve an enabled module's effective dated visit-limit rule on ``day``."""
        rules = self.visit_limit_rules.get(module_name)
        if not rules:
            raise ValueError("no_applicable_rule")
        return visit_limits_engine.applicable(
            rules, period, day, coverage=coverage, exception=exception, group=group, count_unit=count_unit)

    def module(self, name):
        """An enabled module that has its own routes; anything else is refused."""
        found = next((module for module in self.modules if module.name == name and module.api is not None), None)
        if found is None:
            raise ValueError("bad_request")
        return found
