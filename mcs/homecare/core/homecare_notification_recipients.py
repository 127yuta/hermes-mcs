"""事業所内通知の宛先とメンションを、現在の職員・当番から解決する。"""
from __future__ import annotations

from datetime import datetime
import re
import time

import homecare_duties
import homecare_records as records
from homecare_visits import SITE_TIME


def active_staff_ids(db):
    """Active staff members in this tenant."""
    return [row["staff_id"] for row in db.execute(
        "SELECT staff_id FROM staff WHERE active=1 ORDER BY staff_id")]


def admin_staff_ids(db):
    """Active administrator staff members in this tenant."""
    return [row["staff_id"] for row in db.execute(
        "SELECT staff_id FROM staff WHERE active=1 AND admin=1 ORDER BY staff_id")]


def current_duty_staff_ids(db, now=None):
    """Active staff currently on duty in the office timezone (JST)."""
    dt = datetime.fromtimestamp(time.time() if now is None else now, SITE_TIME)
    return homecare_duties.duty_staff_ids(db, dt.hour * 60 + dt.minute)


_MENTION_PUNCTUATION = r"\s、。,.!?！？:：;；/／()（）\[\]「」『』<>"
_MENTION_PREFIX = re.compile(rf"[{_MENTION_PUNCTUATION}]")
_MENTION_BOUNDARY = re.compile(rf"^(?:さん|様|先生|氏|君)?(?=$|[{_MENTION_PUNCTUATION}@＠])")
_MENTION_GROUPS = {"全員": "all", "all": "all", "当番": "duty", "onduty": "duty"}
_MENTION_WITH_ID = re.compile(r"^([^@\n]{1,60}?)（職員ID")
_MENTION_ID = re.compile(r" ([1-9][0-9]{0,18})）")


def _mention_target(rest, names, candidates):
    """Return one token and its length. A specified ID may never fall back to the name alone."""
    qualified = _MENTION_WITH_ID.match(rest)
    if qualified:
        label = qualified.group(1)
        identity = _MENTION_ID.match(rest, qualified.end())
        if not identity:
            raise records.InvalidFields(["mention_target"])
        target = int(identity.group(1))
        if label in names:
            if target in names[label] and _MENTION_BOUNDARY.match(rest[identity.end():]):
                return ("staff", target), identity.end()
            raise records.InvalidFields(["mention_target"])
        # A former name can include spaces and punctuation. Only treat the ID
        # as a separate citation if that sentence names its own matching person.
        parts = re.split(r"[。！？!?]", label)
        if len(parts) == 1 or target not in names.get(parts[-1].strip(), ()):
            raise records.InvalidFields(["mention_target"])
    for token in candidates:
        length = len(token)
        group = _MENTION_GROUPS.get(token)
        head = rest[:length]
        if (head.lower() if group else head) != token or not _MENTION_BOUNDARY.match(rest[length:]):
            continue
        if rest.startswith("（職員ID", length):
            raise records.InvalidFields(["mention_target"])
        if group:
            return (group, None), length
        if len(names[token]) != 1:
            raise records.InvalidFields(["mention_target"])
        return ("staff", next(iter(names[token]))), length
    if qualified:
        raise records.InvalidFields(["mention_target"])
    return None, 0


def parse_text_mention_tokens(db, text, *, previous=False, unqualified=None, new_bare_ids=()):
    """Parse unique mentions. Old text can still be corrected after staff names or membership change."""
    raw = str(text or "")
    if "@" not in raw and "＠" not in raw:
        return []
    normalized = "\n".join(line for line in raw.splitlines() if not line.lstrip().startswith((">", "＞")))
    normalized = normalized.replace("＠", "@")
    if "@" not in normalized:
        return []

    names = {}
    for row in db.execute("SELECT staff_id, name FROM staff WHERE active=1"):
        name = row["name"].strip()
        for alias in (name, "".join(name.split())):
            if alias:
                names.setdefault(alias, set()).add(row["staff_id"])
    candidates = sorted(dict.fromkeys((*_MENTION_GROUPS, *names)), key=len, reverse=True)
    # Compare old spellings independently of resolving the rest of the line.
    # A later citation can refer to retired staff and invalidate the entire match.
    guarded = [name for name, ids in names.items() if ids.intersection(new_bare_ids)] if new_bare_ids else ()
    tokens = {}
    pos = 0
    while (marker := normalized.find("@", pos)) >= 0:
        pos = marker + 1
        if marker and not _MENTION_PREFIX.match(normalized[marker - 1]):
            continue
        if any(normalized.startswith(name, pos) and _MENTION_BOUNDARY.match(normalized[pos + len(name):])
               for name in guarded):
            raise records.InvalidFields(["mention_target"])
        try:
            token, length = _mention_target(normalized[pos:], names, candidates)
        except records.InvalidFields:
            if previous:
                continue
            raise
        if token:
            tokens[token] = None
            if unqualified is not None and token[0] == "staff" and not _MENTION_WITH_ID.match(normalized[pos:pos + length]):
                unqualified.add(token[1])
        pos += length
    return list(tokens)


def resolve_text_mention_sources(db, text, *, now=None, previous=False):
    """Resolve non-quoted mention tokens in ``text`` into per-source staff sets and ordered recipients."""
    bare = set()
    tokens = parse_text_mention_tokens(db, text, previous=previous, unqualified=bare)
    ordered = {}
    via_name = set()
    via_duty = set()
    via_all = set()
    for kind, val in tokens:
        if kind == "all":
            targets = active_staff_ids(db)
            via_all.update(targets)
        elif kind == "duty":
            targets = current_duty_staff_ids(db, now=now)
            via_duty.update(targets)
        else:
            targets = (val,)
            via_name.add(val)
        for sid in targets:
            ordered[sid] = None
    return {
        "ordered": list(ordered),
        "via_name": via_name,
        "unqualified": bare,
        "via_duty": via_duty,
        "via_all": via_all,
        "has_duty": ("duty", None) in tokens,
        "has_all": ("all", None) in tokens,
    }


def resolve_text_mentions(db, text, *, now=None, previous=False):
    """Extract staff IDs mentioned in non-quoted lines of ``text`` via @氏名, @全員/@all, or @当番/@onduty.

    Uses longest-match positional scanning with token boundary checks so a shorter staff name never
    matches as a prefix of a longer staff name, and quoted lines (starting with ``>`` / ``＞``) never
    re-trigger mentions (such as a rotated ``@当番``).
    """
    return resolve_text_mention_sources(db, text, now=now, previous=previous)["ordered"]
