"""What the access record of a care-board read names: each patient, or a cross-patient screen's range and count (#602)."""
from __future__ import annotations

import re
from urllib.parse import parse_qs

# Screens that show many patients at once, each with the only arguments its own read narrows by. An argument the
# read ignores would let whoever opens the screen write a range that was never applied. Opening one of the rows is
# recorded under that patient as before.
CROSS_PATIENT = {
    "patients": ("scope", "filter", "station", "cursor"), "people": ("scope", "filter", "station"),
    "followups": ("scope", "kinds", "badge", "cursor"), "summaries": ("scope", "cursor"), "board": ("scope",),
    "facility-board": ("scope", "facility"), "search-all": ("scope",), "digest": ("scope", "days"),
    "chats": ("scope", "cursor", "replies_cursor"),
    "homecare.patients": ("scope", "link"), "homecare.scope": ("scope",), "homecare.link_candidates": (),
    "homecare.professional_directory": ("scope",), "homecare.professional_roles": ("scope",),
    "homecare.participation": (), "homecare.suggestions": ("scope", "kind", "before"),
    "homecare.notifications": ("category", "severity", "unread", "snoozed", "bookmarked", "dismissed", "before"),
    "homecare.notifications.poll": (),
    "homecare.messages": ("channel", "mentions", "unacked", "unresolved", "bookmarked", "before"),
    "homecare.tasks": ("scope", "view", "status", "assignee", "priority", "due_bucket", "overview", "bookmarked",
                       "before"),
    "homecare.handover": ("hours", "overview"),
    "requests_all": ("status", "assignee", "mine")}
# Switches count only at the one value their read acts on; any other value leaves the list whole.
_FLAGS = {**dict.fromkeys(("overview", "unread", "snoozed", "bookmarked", "dismissed", "mentions", "mine", "unacked",
                           "unresolved"), "1"), "link": "unlinked"}
_OVERRIDES = {"dismissed": ("snoozed", "unread"), "snoozed": ("unread",)}  # as the notification list applies them
# Free text its read does not check against a fixed list: only that the list was narrowed by one.
_NAMED = {("patients", "station"), ("people", "station"), ("requests_all", "assignee"), ("homecare.suggestions", "kind")}
_NEXT_PAGE = {"cursor", "replies_cursor", "before", "offset"}
_SCOPE = re.compile(r"all|mine|home|(?:facility|unit):[0-9]{1,19}")
_CODES = re.compile(r"[a-z0-9_:,.\-]{1,60}")
_HOURS = re.compile(r"[1-9]|[1-9][0-9]|1[0-5][0-9]|16[0-8]")  # the handover read cuts anything longer to 168


def fields(kind, query, project, patients, *, range_fields=None) -> dict:
    """The record fields for one answered read.

    A search, or a list narrowed to one patient, still lists the patients: its range cannot be written
    down without the search term, or is that one patient."""
    # Occupations supply the arguments applied by their own cross-patient read.
    if range_fields is None:
        range_fields = CROSS_PATIENT.get(kind)
    asked = {name: values[0] for name, values in parse_qs(query or "").items()}
    if (range_fields is None or asked.get("q") or (kind == "search-all" and asked.get("group"))
            or asked.get("project") or asked.get("patient")
            or asked.get("scope", "").startswith("person:")):
        return {"project_id": project, "patients": patients}
    if kind == "homecare.tasks":
        asked.setdefault("view", "mine")  # what the list shows when no view is named
    ignored = {name for winner, losers in _OVERRIDES.items() if asked.get(winner) == "1" for name in losers}
    used = [name for name in range_fields if name in asked and name not in ignored]
    scope = asked["scope"] if "scope" in used else "all"
    parts = ["scope=" + (scope if _SCOPE.fullmatch(scope) else "other")]
    for name in used:
        if name in _FLAGS:
            if asked[name] == _FLAGS[name]:
                parts.append(name if asked[name] == "1" else f"{name}={asked[name]}")
        elif (kind, name) in _NAMED:
            parts.append(name)
        elif name != "scope" and name not in _NEXT_PAGE:
            known = _HOURS if name == "hours" else _CODES
            parts.append(f"{name}={asked[name] if known.fullmatch(asked[name]) else 'other'}")
    if _NEXT_PAGE.intersection(used):
        parts.append("next_page")
    return {"project_id": project, "shown": len(set(patients)), "channel": ";".join(parts)}
