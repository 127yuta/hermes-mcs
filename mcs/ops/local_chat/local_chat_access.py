"""What the access record of a care-board read names: each patient, or a cross-patient screen's range and count (#602)."""
from __future__ import annotations

import re
from urllib.parse import parse_qs

# Screens that show many patients at once, each with the arguments that narrow it to a fixed code or an ID its read
# has already checked. Opening one of their rows is recorded under that patient as before.
CROSS_PATIENT = {
    "patients": ("filter",), "people": ("filter",), "followups": ("kinds", "badge"), "summaries": (), "board": (),
    "facility-board": ("facility",), "search-all": (), "digest": ("days",), "chats": (),
    "homecare.patients": (), "homecare.scope": (), "homecare.link_candidates": (), "homecare.participation": (),
    "homecare.suggestions": ("kind",), "homecare.notifications": ("category", "severity"),
    "homecare.notifications.poll": (), "homecare.messages": ("channel",),
    "homecare.tasks": ("view", "status", "assignee", "priority", "due_bucket"), "homecare.handover": ("hours",),
    "homecare.pharmacy.cooperation.events.unlinked": (), "requests_all": ("status",)}
_FLAGS = ("overview", "unread", "snoozed", "bookmarked", "dismissed", "mentions", "mine", "unacked", "unresolved")
_NAMED = ("station", "assignee")  # may be a name someone typed: only that the list was narrowed by one
_NEXT_PAGE = ("cursor", "replies_cursor", "before", "offset")
_CODES = re.compile(r"[a-z0-9_:,.\-]{1,60}")


def fields(kind, query, project, patients) -> dict:
    """The record fields for one answered read.

    A search, or a list narrowed to one patient, still lists the patients: its range cannot be written
    down without the search term, or is that one patient."""
    asked = {name: values[0] for name, values in parse_qs(query or "").items()}
    scope = asked.get("scope", "all")
    if kind == "homecare.tasks":
        asked.setdefault("view", "mine")  # what the list shows when no view is named
    if (kind not in CROSS_PATIENT or asked.get("q") or asked.get("project") or asked.get("patient")
            or scope.startswith("person:")):
        return {"project_id": project, "patients": patients}
    codes = CROSS_PATIENT[kind]
    parts = [f"scope={_code(scope)}", *(f"{name}={_code(asked[name])}" for name in codes if name in asked)]
    parts += [name for name in _FLAGS if asked.get(name) == "1"]
    parts += [name for name in _NAMED if name in asked and name not in codes]
    if any(name in asked for name in _NEXT_PAGE):
        parts.append("next_page")
    return {"project_id": project, "shown": len(set(patients)), "channel": ";".join(parts)}


def _code(value):
    return value if _CODES.fullmatch(value) else "other"
