"""The shape of a registered report: the core's own and those a module contributes as ``api.REPORTS`` (#1177).

Kept apart from homecare_outputs, which reads the visits and so cannot be imported by homecare_modules.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

FORMATS = ("print", "csv")


@dataclass(frozen=True)
class Report:
    """One list a person prints or saves as CSV.

    ``fieldsets`` maps the name of each set of items to its column names; the first is the default.
    ``clean_scope(scope)`` returns the checked scope, always with a ``date``, or raises ``InvalidFields``. What it
    returns is stored with the output record, so it holds ids and dates, never a name.
    ``rows(db, registry, scope, *, actor, allowed)`` returns one dict per row, fieldset name -> cells. ``allowed`` is
    the launch scope: rows of a patient outside it are never returned (homecare_outputs.scoped_patients).
    With ``expects_visits`` a request may name the visits its screen showed and ``rows`` also takes
    ``expected_visits``; without it such a request is refused, never silently unchecked. One person's screen shows the
    visits they make and those they go along on."""
    label: str
    formats: tuple[str, ...]
    fieldsets: dict[str, tuple[str, ...]]
    clean_scope: Callable
    rows: Callable
    expects_visits: bool = False

    def __post_init__(self):
        if (not isinstance(self.label, str) or not self.label
                or not isinstance(self.formats, tuple) or not self.formats or not set(self.formats) <= set(FORMATS)
                or not isinstance(self.fieldsets, dict) or not self.fieldsets
                # The output record holds a fieldset name of up to 40 characters.
                or any(not isinstance(name, str) or not 0 < len(name) <= 40
                       or not isinstance(columns, tuple) or not columns
                       or not all(isinstance(column, str) and column for column in columns)
                       for name, columns in self.fieldsets.items())
                or not callable(self.clean_scope) or not callable(self.rows)):
            raise ValueError("malformed report")
