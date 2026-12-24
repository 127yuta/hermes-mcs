"""The update on offer: written by the daily check, read by the care board without git or network."""
from __future__ import annotations

from contextlib import suppress
import json
import os
import re
import time

import safe_io
import update_policy

FILENAME = "update_offer.json"
UNDO_FILENAME = "update_undo.json"
RECOVERY_DIR = "~/.mcs-recovery"
LIMIT = 4 * 1024 * 1024
STALE_S = 3 * 86400          # the check runs daily; three missed days mean "unknown", not "up to date"
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_REF_RE = re.compile(r"refs/heads/[A-Za-z0-9_./-]+")
# Only what the existing plan decided; nothing here is judged a second time.
_IMPACT = ("route", "blockers", "reinstall", "schema_bump", "restarts", "recovery_tool_changed",
           "settings_migration", "provider_settings_migration", "reinstall_requires_recovery_repair", "rollback")
# A plan that could not finish carries only its blockers. The page still has to show them, and what the plan never
# found out is said to be unknown; an unknown reinstall is no list of reasons, and the blockers refuse the update.
_UNPLANNED = {"reinstall": [], "restarts": ["未確認"], "rollback": "unverified"}
ROLLBACKS = ("program", "homecare", "none", "unverified")
_IMPACT_LISTS = ("blockers", "reinstall", "restarts")
# Fields required in every v1 offer. Older writers omit the improvements section.
_TEXTS = ("version", "summary", "before", "features", "fixes", "notes")


def recovery_tool_outdated(checkout, folder=None) -> bool:
    """Whether the installed watchdog differs from the one this version ships. None installed is fine."""
    try:
        with open(os.path.join(folder or os.path.expanduser(RECOVERY_DIR), "mcs_recover.py"), "rb") as stream:
            installed = stream.read()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        with open(os.path.join(checkout, "deployment/recovery/mcs_recover.py"), "rb") as stream:
            return installed != stream.read()
    except OSError:
        return True


def build(current, *, target=None, plan=None, versions=(), rolled_back=False, now=None) -> dict:
    """The document for one finished check; ``target`` None means nothing newer is published."""
    return {"v": 1, "checked_at": time.time() if now is None else now, "current": current, "target": target,
            "rolled_back": rolled_back, "versions": list(versions),
            "impact": {key: plan.get(key, _UNPLANNED.get(key)) for key in _IMPACT} if plan else None}


def _without_descriptions(item):
    """Keep every warning, including those for skipped versions."""
    removed = {"features": "", "fixes": ""}
    if "improvements" in item:
        removed["improvements"] = ""
    return {**item, **removed, "cut": sorted({*item["cut"], *removed})}


def write(directory, offer) -> None:
    """Publish the offer, keeping every operator step even when the descriptions must go."""
    body = json.dumps(offer, ensure_ascii=False)
    if len(body.encode()) > LIMIT:
        body = json.dumps({**offer, "versions": [_without_descriptions(item) for item in offer["versions"]]},
                          ensure_ascii=False)
        if len(body.encode()) > LIMIT:
            raise ValueError("update_offer_too_large")      # the reader would refuse it
    safe_io.atomic_write(os.path.join(directory, FILENAME), lambda stream: stream.write(body), mode=0o600)


def clear(directory, name=FILENAME) -> None:
    """Forget the offer when checking is turned off, or the undo once nothing can be undone."""
    with suppress(FileNotFoundError):
        os.unlink(os.path.join(directory, name))


def write_undo(directory, undo) -> None:
    """Publish what undoing the last update needs (update_restore.rollback_outlook)."""
    body = json.dumps(undo, ensure_ascii=False)
    safe_io.atomic_write(os.path.join(directory, UNDO_FILENAME), lambda stream: stream.write(body), mode=0o600)


def read_undo(directory, checkout, pair) -> dict | None:
    """The written outlook when it is about ``pair`` (installed, previous) and that commit is checked out."""
    try:
        undo = safe_io.read_json_nofollow(os.path.join(directory, UNDO_FILENAME), LIMIT)
    except (OSError, ValueError, RecursionError):
        return None
    usable = (isinstance(undo, dict) and undo.get("v") == 1 and (undo.get("from"), undo.get("to")) == pair
              and update_policy.release_tag(undo.get("tag")) and undo.get("reach") in ROLLBACKS
              and isinstance(undo.get("to_name"), str) and type(undo.get("gate")) is bool
              and (undo["reach"] != "homecare" or isinstance(undo.get("homecare_copy"), str))
              and (undo.get("reason") is None or isinstance(undo["reason"], str)))
    return undo if usable and head_sha(checkout) == pair[0] else None


def _line(*parts) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as stream:
        return stream.read(4096).strip()


def head_sha(checkout) -> str | None:
    """The checked-out commit read from git's own files, without starting git."""
    try:
        root = common = os.path.join(checkout, ".git")
        if os.path.isfile(root):               # a linked worktree names its directory in a file
            root = os.path.join(checkout, _line(root).removeprefix("gitdir: "))
            common = os.path.join(root, _line(root, "commondir"))
        sha = _line(root, "HEAD")
        if sha.startswith("ref: "):
            ref = sha.removeprefix("ref: ")
            if not _REF_RE.fullmatch(ref) or ".." in ref:
                return None
            try:
                sha = _line(common, ref)
            except FileNotFoundError:
                with open(os.path.join(common, "packed-refs"), encoding="utf-8") as stream:
                    sha = next((line.split(" ")[0] for line in stream if line.rstrip("\n").endswith(" " + ref)), "")
        return sha if _SHA_RE.fullmatch(sha) else None
    except (OSError, UnicodeError):
        return None


def _commit(value, *, tagless=False) -> bool:
    return (isinstance(value, dict) and isinstance(value.get("sha"), str) and bool(_SHA_RE.fullmatch(value["sha"]))
            and (update_policy.release_tag(value.get("tag")) or (tagless and value.get("tag") is None)))


def _strings(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _valid(offer) -> bool:
    if (not isinstance(offer, dict) or offer.get("v") != 1 or type(offer.get("checked_at")) not in (int, float)
            or not 0 <= offer["checked_at"] < 1e11 or "target" not in offer
            or not _commit(offer.get("current"), tagless=True) or type(offer.get("rolled_back")) is not bool):
        return False
    target, versions, impact = (offer.get(key) for key in ("target", "versions", "impact"))
    if target is None:
        return True
    return bool(_commit(target)
                and isinstance(impact, dict) and isinstance(impact.get("route"), str)
                and impact.get("rollback") in ROLLBACKS
                and all(_strings(impact.get(key)) for key in _IMPACT_LISTS)
                and isinstance(versions, list)
                and all(isinstance(item, dict) and _strings([item.get(key) for key in _TEXTS])
                        and isinstance(item.get("improvements", ""), str)
                        and _strings(item.get("cut")) for item in versions))


def read(directory, checkout, *, now=None) -> dict:
    """{"state": ...} plus the offer. ``available`` and ``current`` are usable answers;
    ``none``, ``broken``, ``stale`` and ``moved`` (another commit is installed) are not."""
    try:
        offer = safe_io.read_json_nofollow(os.path.join(directory, FILENAME), LIMIT)
    except FileNotFoundError:
        return {"state": "none"}
    except (OSError, ValueError, RecursionError):
        return {"state": "broken"}
    if not _valid(offer):
        return {"state": "broken"}
    age = (time.time() if now is None else now) - offer["checked_at"]
    if not -300 <= age <= STALE_S:
        return {"state": "stale", "checked_at": offer["checked_at"]}
    if head_sha(checkout) != offer["current"]["sha"]:
        return {"state": "moved", "checked_at": offer["checked_at"]}
    return {**offer, "state": "available" if offer["target"] else "current"}
