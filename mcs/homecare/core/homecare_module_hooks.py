"""Call signatures for the optional contributions of a home-care occupation (#1713)."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from inspect import Parameter, isfunction, signature
from sqlite3 import Connection
from types import ModuleType
from typing import Protocol


class ModuleHooks(Protocol):
    """Catalog of core calls, not a requirement to implement every hook.

    A missing contribution stays absent. A declared contribution must accept the arguments
    the core actually passes, including keywords. No callback runs while building the registry.
    """

    def read(self, db: Connection, route: str, params: dict, *, registry, mcs_patients, allowed,
             actor_context, care_events) -> object: ...
    def write(self, db: Connection, op: str, body: dict, *, actor, registry, staff_id, allowed,
              care_events) -> object: ...
    def run_importer(self, code: str, ledger_db, homecare_db: Connection, registry, *, limit: int) -> dict: ...
    def communication_subjects(self, db: Connection, kind: str, patient_ids: Sequence[int]) -> dict: ...
    def inquiries_for_contacts(self, db: Connection, patient_id: int, refs: Sequence[dict]) -> dict: ...
    def carryover_scopes(self, db: Connection, patient_id: int, keys: set[int]) -> set[int]: ...
    def offboarding_work_items(self, db: Connection, staff_id: int) -> dict | None: ...
    def visit_progress(self, db: Connection, visit_ids: Sequence[int]) -> dict: ...
    def visit_unsaved(self, db: Connection, visit_ids: Sequence[int]) -> dict: ...
    def building_count_kinds(self) -> tuple: ...
    def schedule_progress(self, db: Connection, items: list, *, ctx) -> dict: ...
    def facility_sheet(self, db: Connection, patient_ids: Sequence[int], day: str) -> dict: ...
    def schedule_checks(self, db: Connection, registry, start: str, end: str) -> Iterable[dict]: ...
    def notices(self, db: Connection, today: str) -> Sequence[dict]: ...
    def notice_tallies(self, db: Connection, today: str) -> Sequence[dict]: ...
    def notice_rules_off(self, db: Connection) -> Iterable[str]: ...
    def outlook(self, db: Connection, patient_ids: Sequence[int], today: str) -> Iterable[dict]: ...
    def calendar_marks(self, db: Connection, patient_id: int, start: str, end: str) -> Iterable[dict]: ...
    def search_providers(self, search) -> dict: ...
    def restrict_search(self, db: Connection, source: str, rows: Iterable) -> Iterable: ...
    def route_rules(self) -> dict: ...
    def recovery_features(self) -> list[str]: ...
    def sheet(self, db: Connection, patient_id: int) -> dict: ...
    def chat_workspace(self, db: Connection, patient_id: int) -> dict: ...
    def compact_chat_workspace(self, db: Connection, patient_id: int) -> dict: ...
    def guidance_visit(self, db: Connection, patient_id: int, module, *, before) -> dict | None: ...
    def brief_supplement(self, db: Connection, ctx, patient_id: int, channel, data, *, scope, digest) -> None: ...
    def register_sections(self, db: Connection, ctx, patient_id: int, *, focus=None, entry=None, actor=None) -> dict: ...


class VisitTasks(Protocol):
    """A module owning visit tasks participates in read, creation and change together."""

    def attach(self, db: Connection, items: list) -> None: ...
    def at_creation(self, db: Connection, visit: dict, values: dict, *, actor: int) -> dict: ...
    def before_change(self, db: Connection, before: dict, after: dict, *, enabled: bool) -> None: ...


class StatisticsHooks(Protocol):
    """The separate statistics contributions of an occupation."""

    def office_counts(self, db: Connection) -> dict: ...
    def overview(self, db: Connection, day: str, month_start: str, month_end: str) -> dict: ...


def _calls(contract):
    for name, method in vars(contract).items():
        if not name.startswith("_") and callable(method):
            params = tuple(signature(method).parameters.values())[1:]  # skip self
            args = tuple(None for p in params if p.kind == Parameter.POSITIONAL_OR_KEYWORD)
            keywords = {p.name: None for p in params if p.kind == Parameter.KEYWORD_ONLY}
            yield name, args, keywords


_API = tuple(_calls(ModuleHooks))
_API_NAMES = frozenset(name for name, _, _ in _API)
_STATISTICS = tuple(_calls(StatisticsHooks))
_VISIT_TASKS = tuple(_calls(VisitTasks))


def _require_call(module, name, hook, args, keywords):
    try:
        signature(hook).bind(*args, **keywords)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{module} declares an invalid {name} callback") from error


def validate(module):
    """Check every supplied callback against the core call without evaluating its annotations."""
    api = module.api
    if isinstance(api, ModuleType):
        # A module may import arbitrary helpers. Its own public functions are the callbacks it offers.
        for name, hook in vars(api).items():
            if (not name.startswith("_") and name not in _API_NAMES
                    and isfunction(hook) and hook.__module__ == api.__name__):
                raise ValueError(f"{module.name} declares an unknown callback: {name}")
    for name, args, keywords in _API:
        hook = getattr(api, name, None)
        if name in ("read", "write"):
            # Earlier modules with no declared routes may carry placeholders for these two methods.
            if not getattr(api, name.upper() + "S", None):
                continue
        elif hook is None:
            continue
        if name == "register_sections":
            # Legacy, split, and entry-specific reads use only the keywords their providers opt into.
            _require_call(module.name, name, hook, args, {})
            split = getattr(api, "REGISTER_WORK_SECTIONS", None)
            entries = getattr(api, "REGISTER_ENTRIES", None) or ()
            if split:
                _require_call(module.name, name, hook, args, {"focus": None})
            if "all" in entries:
                _require_call(module.name, name, hook, args, {"entry": None, "actor": None})
            if split and any(entry != "all" for entry in entries):
                _require_call(module.name, name, hook, args, keywords)
            continue
        _require_call(module.name, name, hook, args, keywords)
    write_context = getattr(getattr(api, "ROUTES", None), "write_context", None)
    if write_context is not None:
        _require_call(module.name, "write_context", write_context, (None, None, None), {})
    tasks = getattr(api, "visit_tasks", None)
    if tasks is not None:
        for name, args, keywords in _VISIT_TASKS:
            _require_call(module.name, "visit_tasks." + name, getattr(tasks, name, None), args, keywords)
    for name, args, keywords in _STATISTICS:
        hook = getattr(module.statistics, name, None)
        if hook is not None:
            _require_call(module.name, name, hook, args, keywords)
