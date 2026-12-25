"""「システムのお知らせ」: 種類・見える人・文面をここだけで決め、更新の記録と変更履歴から組み立てる。患者の情報は読まない。"""
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import os
import sqlite3
import time

import homecare_notifications
import homecare_staff_login
import local_chat_notifications
import mcs_util
import safe_io
import update_developers
import update_discovery
import update_journal
import update_offer
import update_policy
import update_reservation
from postinstall_watch import REPOSITORY_URL

HISTORY = 10                    # announcements listed, newest first
NOTIFY_WITHIN_S = 7 * 86400     # an older event is history, not news for the bell
CHANGELOG_LIMIT = 64 * 1024 * 1024
# Results the recovery (update_recovery and mcs_recover) records for an update it returned to the version before.
# An interrupted undo is recorded under "rollback:<tag>", so it never reads as a failed update.
RECOVERED = ("merge_aborted", "interrupted_pre_merge", "mixed_tree_reset", "post_merge_reverted")
# An approved undo that ended with the version still installed.
UNDO_FAILED = ("rollback_failed", "expired", "interrupted_recovered", update_developers.NOT_REGISTERED)


@dataclass(frozen=True)
class Kind:
    """One announcement type. Adding a type needs an entry here and a source in ``items``."""

    label: str
    tone: str
    title: str
    summary: str
    everyone: bool
    severity: str = "normal"


KINDS = {
    "available": Kind("新しい版", "planned", "新しい版 {tag} があります",
                      "変更点と更新前の確認事項を読んでください。まだ更新していません。", everyone=False),
    "scheduled": Kind("予定", "planned", "{tag} への更新を予定しています",
                      "{when}、ケアボードが数分間使えなくなります。予定が変わったときは、もう一度お知らせします。",
                      everyone=True),
    "cancelled": Kind("取り消し", "", "{tag} への更新の予定を取り消しました",
                      "いまの版をそのまま使えます。", everyone=True),
    "missed": Kind("行われず", "", "{tag} への更新は予定の時間に行われませんでした",
                   "いまの版をそのまま使えます。", everyone=True),
    "returning": Kind("予定", "planned", "{tag} を元の版へ戻します",
                      "{when}、ケアボードが数分間使えなくなります。", everyone=True),
    "undo_failed": Kind("戻せず", "warn", "{tag} を元の版へ戻せませんでした",
                        "ケアボードを動かしているMacの端末で mcs update status を実行し、状況を確認してください。",
                        everyone=False, severity="important"),
    "updated": Kind("更新済み", "done", "{tag} に更新しました",
                    "変わったことを「システムのお知らせ」で確認できます。", everyone=True),
    "failed": Kind("更新できず", "warn", "{tag} への更新を行えませんでした",
                   "ケアボードを動かしているMacの端末で mcs update status を実行し、状況を確認してください。",
                   everyone=False, severity="important"),
    "rolled_back": Kind("元に戻した", "warn", "{tag} から元の版へ戻しました",
                        "この更新で増えた機能は使えなくなっています。", everyone=True),
}


def _item(kind, tag, at, *, when="", **extra):
    meta = KINDS[kind]
    return {"key": f"sysnotice:{kind}:{tag}" + ("" if kind == "available" else f":{int(at)}"),
            "kind": kind, "label": meta.label, "tone": meta.tone, "tag": tag, "at": at,
            "title": meta.title.format(tag=tag), "summary": meta.summary.format(when=when), "everyone": meta.everyone,
            "severity": meta.severity, "url": f"{REPOSITORY_URL}/releases/tag/{tag}", **extra}


def _planned(data_dir, state, now) -> list[dict]:
    """The approved update or undo that has not started, the morning one that was withdrawn or missed, or the undo that failed. An unreadable ledger names none:
    the developer's page says so, and this list still shows the rest."""
    with suppress(OSError, ValueError, sqlite3.Error):
        row = update_reservation.read(os.path.join(data_dir, "ledger.db"), state, now=now,
                                      lookback=NOTIFY_WITHIN_S + update_reservation.LOOKBACK_S)
        if row and row["undo"]:
            if row["status"] in update_reservation.UNFINISHED:
                return [_item("returning", row["tag"], row["at"], when="まもなく")]
            return [_item("undo_failed", row["tag"], row["at"])] if row["status"] in UNDO_FAILED else []
        if row and row["status"] in update_reservation.UNFINISHED:
            begin = datetime.fromtimestamp(row["not_before"], timezone(timedelta(hours=9)))
            when = "まもなく" if row["start"] == update_reservation.NOW else f"{begin.month}月{begin.day}日の朝5時から7時の間に"
            return [_item("scheduled", row["tag"], row["at"], when=when)]
        # Everyone was told of a morning plan, so its end is told too. A removed developer's approval is withdrawn.
        if row and row["start"] == update_reservation.MORNING:
            # A withdrawal at the last check is recorded as the reason for a failed start.
            reason = str(row.get("detail")).partition(" ")[0] if row["status"] == "failed" else row["status"]
            if reason in ("cancelled", update_developers.NOT_REGISTERED, "update_disabled"):
                return [_item("cancelled", row["tag"], row["at"])]
            # The window may also close while the updater prepares; the event is its end, not the approval.
            if reason in ("reservation_expired", "expired"):
                return [_item("missed", row["tag"], row["not_after"])]
    return []



@lru_cache(maxsize=4)
def _contained_release(checkout, sha) -> str | None:
    """Newest release tag whose commit the named commit contains; None when the commit or
    the tags cannot be read, or it contains none. The sha never changes what it contains,
    so the answer is cached forever."""
    try:
        names = update_discovery.git_output(["tag", "--merged", sha, "--list"],
                                            checkout=checkout, environment=os.environ).split()
    except update_discovery.DiscoveryError:
        return None
    versions = [(key, name) for name in names
                if update_policy.release_tag(name) and (key := update_policy.version_key(name))]
    if not versions:
        return None
    return max(versions)[1]


def _candidate_release(checkout, rows, applied):
    """The one synthesized update notice for a journal whose newest applied row is a local
    candidate: agent-run upgrades (docs/guides/UPGRADE_AGENT.md) apply fixed candidate commits
    instead of release tags, and without this the newest notice would stall at the last release
    the tag lane ever applied, however many releases the running build has passed since.
    Only the newest row matters: the window of one notice already covers every skipped version."""
    if not rows:
        return None
    tag = rows[-1].get("tag")
    if not isinstance(tag, str) or not tag.startswith("candidate:"):
        return None
    sha = tag[len("candidate:"):]
    if not update_discovery.COMMIT_SHA_RE.fullmatch(sha):
        return None
    nearest = _contained_release(checkout, sha)
    if nearest is None:
        return None
    since = applied[-1]["tag"] if applied else None
    if since and update_policy.version_key(nearest) <= update_policy.version_key(since):
        return None
    item = _item("updated", nearest, rows[-1]["at"], latest=True, since=since)
    # The candidate line moves forward with every apply, but the newest release inside it is the
    # same event: a stable key keeps the bell from ringing again for it after each candidate apply,
    # and lets it ring once when the line first crosses a newer release.
    item["key"] = f"sysnotice:updated:{nearest}"
    return item


def _announcements(data_dir, now) -> dict:
    """``items`` for every reader and before the list is cut to its length."""
    checkout = os.path.dirname(os.path.abspath(data_dir))
    offer = update_offer.read(data_dir, checkout, now=now)
    state = update_journal.load_state(os.path.join(data_dir, "update_state.json"))
    found = []
    if offer["state"] == "available":
        tag = offer["target"]["tag"]
        # The saved check does not know of a rollback made after it.
        offer = {**offer, "rolled_back": offer["rolled_back"] or update_reservation.went_back(state, tag)}
        found.append(_item("available", tag, offer["checked_at"], offer=offer))
    readable = not state.get("_corrupt")
    if readable:
        found += _planned(data_dir, state, now)
        done = {}                       # tag -> when it was last applied
        rows = [row for row in state["applied"] if row.get("at")]
        applied = [row for row in rows if update_policy.release_tag(row.get("tag"))]
        candidate = _candidate_release(checkout, rows, applied)
        for index, row in enumerate(applied):
            done[row["tag"]] = row["at"]
            found.append(_item("updated", row["tag"], row["at"],
                               latest=index == len(applied) - 1 and candidate is None,
                               since=applied[index - 1]["tag"] if index else None))
        if candidate is not None:
            found.append(candidate)
        for tag, attempt in state["attempts"].items():
            if not update_policy.release_tag(tag) or not isinstance(attempt, dict):
                continue
            # A failed retry replaces the attempt, but not the rollback everyone should hear about.
            returned = update_reservation.returned_at(attempt)
            if type(returned) in (int, float) and returned > done.get(tag, 0):
                found.append(_item("rolled_back", tag, returned))
            if (attempt.get("result") in ("failed", *RECOVERED)
                    and type(attempt.get("at")) in (int, float) and attempt["at"] > done.get(tag, 0)):
                found.append(_item("failed", tag, attempt["at"]))
    # What can be done next stays first; the rest is history.
    found.sort(key=lambda item: (item["kind"] not in ("scheduled", "returning", "available"), item["kind"] == "available", -item["at"]))
    return {"offer": offer["state"], "checked_at": offer.get("checked_at"), "readable": readable, "items": found}


def _listed(found, everyone) -> list[dict]:
    """The announcements one page lists. A run of failures only managers see takes no place from an update
    everybody is told about: the managers' page keeps those as well."""
    shared = [item for item in found if item["everyone"]][:HISTORY]
    return shared if everyone else [item for place, item in enumerate(found) if place < HISTORY or item in shared]


def items(data_dir, *, now=None, everyone=False) -> dict:
    """{"offer": state, "checked_at", "readable", "items"} from the saved check and update journal.
    ``everyone`` keeps what all staff may see; otherwise the list is the one for those who decide."""
    answer = _announcements(data_dir, now)
    return {**answer, "items": _listed(answer["items"], everyone)}


def _signature(st):
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size


@lru_cache(maxsize=2)
def _released(path, signature, windows):
    """Parse once for all visible updates. Cache only their selected sections, never the source file."""
    size = signature[-1]
    if size > CHANGELOG_LIMIT:
        raise ValueError
    raw, opened = safe_io.read_regular_nofollow(path, size, ValueError, with_stat=True)
    if len(raw) != size or signature != _signature(opened):
        raise ValueError
    key = update_policy.version_key
    latest = max((tag for tag, _ in windows), key=key)
    first = min((since or "v0.0.0" for _, since in windows), key=key)
    versions = update_policy.parse_release_notes(raw.decode("utf-8"), latest, first)
    indexed = [(key(version["version"]), version) for version in versions]
    result = {}
    for tag, since in windows:
        end = key(tag)
        if since:
            begin = key(since)
            rows = [version for number, version in indexed if begin < number <= end]
        else:
            # No known previous install. An older release is not a substitute for a missing heading.
            rows = [version for number, version in indexed if number == end][-1:]
        result[tag, since] = rows
    return result


def _versions(items, data_dir):
    """Align one group of release sections with each announcement, including missing history."""
    windows = tuple((item["tag"], item["since"]) for item in items if item["kind"] == "updated")
    released = {}
    path = os.path.join(os.path.dirname(os.path.abspath(data_dir)), "CHANGELOG.md")
    if windows:
        with suppress(OSError, ValueError):
            released = _released(path, _signature(os.stat(path, follow_symlinks=False)), windows)
    for item in items:
        if item["kind"] == "available":
            yield item["offer"]["versions"]
        elif item["kind"] == "updated":
            yield released.get((item["tag"], item["since"]), [])
        else:
            yield []


def developer_staff(cfg, homecare) -> list[int]:
    """Active staff members whose developer registration is valid now."""
    return [entry["staff_id"] for entry in update_developers.entries(cfg)
            if entry.get("staff_id") is not None and update_developers.registration(
                cfg, entry["actor"], login_of=lambda staff_id: homecare_staff_login.staff_login(staff_id, homecare))]


def sync(db, server, *, now=None) -> int:
    """Tell each reader once about recent announcements through the existing bell. A room-restricted
    launch tells nobody: it has no page that could open them."""
    data_dir = local_chat_notifications._data_dir(server)
    if data_dir is None or server.allowed is not None:
        return 0
    now = time.time() if now is None else now
    fresh = [item for item in items(data_dir, now=now)["items"]
             if item.get("latest", True) and now - item["at"] <= NOTIFY_WITHIN_S]
    if not fresh:
        return 0
    # Unreadable settings mean no known developers: announcements go on, developer rights stay closed.
    return homecare_notifications.sync_system_notices(
        db, fresh, managers=developer_staff(mcs_util.config_read_state()[0], getattr(server, "homecare", None)), now=now)


def read(handler, query):
    """Announcements this reader may see. Room-restricted sessions have no office-wide pages."""
    server, user = handler.server, handler.user
    if server.allowed is not None or (server.tailnet_host and user is None):
        handler._send(403)
        return
    if query:
        handler._error(400, "bad_request")
        return
    data_dir = local_chat_notifications._data_dir(server)
    if data_dir is None:
        handler._json(200, {"offer": "none", "checked_at": None, "readable": False, "items": []})
        return
    try:
        developer = user is not None and user["staff_id"] in developer_staff(mcs_util.config_read_state()[0], server.homecare)
        manager = user is None or bool(user.get("admin")) or developer
        answer = items(data_dir, everyone=not manager)
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "status_unavailable")
        return
    shown = [{**{key: item[key] for key in ("key", "kind", "label", "tone", "tag", "at", "title", "summary", "url")},
              "versions": versions, "rolled_back": item.get("offer", {}).get("rolled_back", False),
              "manage": developer and item["kind"] in ("available", "scheduled", "returning", "undo_failed")}
             for item, versions in zip(answer["items"], _versions(answer["items"], data_dir), strict=True)]
    answer = {**answer, "items": shown}
    if not manager:                     # what is on offer is for the people who decide
        answer.update(offer=None, checked_at=None)
    if server.tailnet_host and not handler._audit("view", "system_news", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, answer)
