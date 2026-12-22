"""How far the current home-care write may go without a signed-in staff member (#452).

The dispatcher bounds one write to a level and the places that confirm clinical work ask for theirs, so a
confirmation is refused wherever it is reached. Outside a bounded write (tools, tests) nothing is limited.
Who may confirm (the qualification) is checked separately.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

# Lowest first. ``clinical_confirm`` is never granted without a session.
LEVELS = ("read_only", "nonclinical_write", "clinical_draft", "clinical_confirm")

_ALLOWED = ContextVar("homecare_write_level", default="clinical_confirm")


@contextmanager
def bounded(level):
    token = _ALLOWED.set(level)
    try:
        yield
    finally:
        _ALLOWED.reset(token)


def require_level(level):
    if LEVELS.index(level) > LEVELS.index(_ALLOWED.get()):
        raise ValueError("auth_required")
