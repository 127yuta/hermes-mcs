"""The declarative route-registry contract shared by the core and module homecare APIs (#933).

A route is one entry in a plain dict: reads map their route name to a ``read`` entry, writes map
their op name to a ``write`` entry. Adding a route means adding one entry and its handler; the
dispatcher in ``homecare_api`` / the module api never grows a branch. The metadata mirrors the
current actor requirement and transaction shape of each route, plus what each route asks of a launch
without a sign-in (#452, #457) and whether it hands information out. What each launch may do is tabled in
docs/specs/homecare-permission-matrix.md.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
import sqlite3
from types import SimpleNamespace

import homecare_auth


SUBJECTS = frozenset({"patient", "office", "reference", "self"})
EFFECTS = frozenset({None, "output"})


# The request key, the patient-bearing table and its key column, and whether to look in ``values``.
# Table expressions, including joins, come exclusively from the server's route declarations.
RowRefs = tuple[tuple[str, str, str, bool], ...]


@dataclass(frozen=True)
class Scope:
    """Private scope decisions on a single route. SQL names never enter the published route list."""

    row_refs: RowRefs = ()
    alternate: tuple[str, RowRefs] | None = None
    office_wide: bool = False
    snapshot: bool = False

    def __post_init__(self):
        if self.alternate is not None and (not isinstance(self.alternate, tuple) or len(self.alternate) != 2
                                           or not isinstance(self.alternate[0], str) or not self.alternate[0]):
            raise ValueError("invalid scope alternate")
        for refs in (self.row_refs, self.alternate[1] if self.alternate else ()):
            if not isinstance(refs, tuple) or any(
                    not isinstance(ref, tuple) or len(ref) != 4 or type(ref[3]) is not bool
                    or not all(isinstance(name, str) and name for name in ref[:3]) for ref in refs):
                raise ValueError("invalid scope row reference")

    def references(self, body):
        if self.alternate and self.alternate[0] in body:
            return self.alternate[1]
        return self.row_refs


DEFAULT_SCOPE = Scope()


def row_references(writes):
    """Index the declarations for the exhaustive scope checks, including core extension routes."""
    return {name: entry["scope"].row_refs for name, entry in writes.items() if entry["scope"].row_refs}


def _require_declaration(level, effect):
    if level not in homecare_auth.LEVELS:
        raise ValueError(f"unknown route level: {level!r}")
    if effect not in EFFECTS:
        raise ValueError(f"unknown route effect: {effect!r}")


def read(handler, *, actor="none", subject, level="read_only", effect=None, row_refs: RowRefs = ()):
    """One read route's entry: the handler takes ``(db, params, ctx)`` inside a ledger snapshot.

    ``subject`` declares whose information the route answers (#1147); it is required so a new read
    cannot register without the decision. ``"patient"`` is one patient's data — the dispatch refuses
    an out-of-scope ``patient``/``patient_id`` before the handler runs. Occupation modules can declare
    ``row_refs`` for record ids. Core read handlers check indirect references themselves. ``"office"`` is data
    across patients or the office itself, which the handler filters or refuses inside the launch
    scope. ``"reference"`` answers no patient data at all. ``"self"`` implements its own scope
    answer — the register and the linking workflow scrub what they reach beyond the launch scope —
    and skips the central refusal; it belongs to the core's linking routes and never to a module's
    clinical data.

    ``level`` is what a launch must be allowed to do to use the route, in the same steps as a write's. The default,
    the lowest, is open to every launch. ``effect`` is as for a write."""
    if subject not in SUBJECTS:
        raise ValueError(f"unknown read subject: {subject!r}")
    _require_declaration(level, effect)
    return {"handler": handler, "actor": actor, "transactional": False, "idempotent": True, "kind": "read",
            "subject": subject, "level": level, "effect": effect, "scope": Scope(row_refs)}


def write(handler, *, actor="required", transactional=True, idempotent=False, level, dated_request_key=False,
          effect=None, row_refs: RowRefs = (), alternate: tuple[str, RowRefs] | None = None,
          office_wide=False, snapshot=False):
    """One write op's entry: the handler takes ``(db, body, op, ctx)``.

    ``row_refs`` declares indirect patient ids. The remaining scope options apply only to occupation modules.
    ``alternate`` replaces that set when its key is present.
    ``office_wide`` excludes restricted launches. A read-only POST preview can request one ``snapshot``.

    ``transactional`` records that the op's writes happen inside one transaction (the handler or its
    domain functions open it; the dispatcher opens one only to keep a restricted launch's scope check
    and the write atomic). An op that does file or network work outside its transaction is marked False,
    so the dispatcher never holds the write lock across that work. ``idempotent`` records that repeating
    the same request cannot double-apply. ``level`` is what a launch without a sign-in must be allowed to run
    the op (#452); it is required so a new write cannot register without the decision (#457). An op that always
    confirms, or rewrites confirmed clinical content without asking for a qualification, declares
    ``clinical_confirm``; one that confirms only for some input declares its floor and the check sits where it confirms.
    ``dated_request_key`` marks a module op whose handler stores its answer through ``homecare_write_requests.once``
    under a key that starts with the time it was issued, so a key older than the stored answers is refused.
    ``effect="output"`` marks an op that hands information out of the ledger (print, CSV, copied text) and leaves an
    output record. It says what the op does, not who may run it: that stays with ``level`` (#457).
    """
    _require_declaration(level, effect)
    if snapshot and transactional:
        raise ValueError("a transactional write cannot use a read snapshot")
    return {"handler": handler, "actor": actor, "transactional": transactional,
            "idempotent": idempotent, "kind": "write", "level": level,
            "dated_request_key": dated_request_key, "effect": effect,
            "scope": Scope(row_refs, alternate, office_wide, snapshot)}


def context(**values):
    """The dispatch context handed to every handler: registry, scope and snapshot collaborators."""
    return SimpleNamespace(**values)


@dataclass(frozen=True)
class ModuleRoutes:
    """The same scope and transaction boundary for route handlers and the original module API."""

    reads: dict | None
    writes: dict
    patient_keys: tuple[str, ...] = ()
    write_context: Callable[..., AbstractContextManager] | None = None
    # Older modules supply their own dispatcher. It is always called *inside* the core guard.
    api: object | None = None


def module_routes(api):
    """Resolve a module's routes without allowing the module to opt out of the launch guard."""
    declared = getattr(api, "ROUTES", None)
    if declared is None:
        return ModuleRoutes(getattr(api, "READS", None), getattr(api, "WRITES", {}), api=api)
    if (type(declared) is not ModuleRoutes or declared.reads is not api.READS or declared.writes is not api.WRITES):
        raise ValueError("invalid module route table")
    return declared


def initial_reads(db, ctx, reads, requests):
    """Run a fixed, server-owned set of first pages in the caller's read transaction.

    The dispatcher checked the level of the page that carries them, not theirs, so only the lowest may ride along."""
    result = {}
    for name, params in requests.items():
        spec = reads[name]
        if (spec["kind"] != "read" or spec["actor"] != "none" or spec["transactional"] or not spec["idempotent"]
                or spec["level"] != homecare_auth.LEVELS[0]):
            raise RuntimeError("invalid_initial_read")
        try:
            page = spec["handler"](db, params, ctx)
        except (sqlite3.Error, ValueError, OverflowError, OSError):
            # The individual section will make its normal request and show a local retry on failure.
            continue
        result[name] = {"params": params, "data": page}
    return result


def describe(reads, writes):
    """The machine-readable route list of one api: names and metadata, without the handler closures."""
    return {"reads": {name: {key: value for key, value in sorted(entry.items()) if key not in ("handler", "scope")}
                      for name, entry in sorted(reads.items())},
            "writes": {name: {key: value for key, value in sorted(entry.items()) if key not in ("handler", "scope")}
                       for name, entry in sorted(writes.items())}}
