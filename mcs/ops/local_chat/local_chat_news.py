"""「システムのお知らせ」: 種類・見える人・文面をここだけで決め、更新の記録・変更履歴・同梱お知らせから組み立てる。患者の情報は読まない。"""
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json
import os
import re
import sqlite3
import time
from urllib.parse import urlsplit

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
NOTICES_LIMIT = 2 * 1024 * 1024
NOTICES_RELPATH = os.path.join("mcs", "ops", "local_chat", "system_notices.json")
JST = timezone(timedelta(hours=9))
# Results the recovery (update_recovery and mcs_recover) records for an update it returned to the version before.
# An interrupted undo is recorded under "rollback:<tag>", so it never reads as a failed update.
RECOVERED = ("merge_aborted", "interrupted_pre_merge", "mixed_tree_reset", "post_merge_reverted")
# An approved undo that ended with the version still installed.
UNDO_FAILED = ("rollback_failed", "expired", "interrupted_recovered", update_developers.NOT_REGISTERED)

BUNDLED_KINDS = frozenset({"policy_change", "usage_guide", "maintenance", "office_notice"})
NOTICE_STATUSES = ("active", "corrected", "retracted")
NOTICE_SEVERITIES = ("info", "normal", "important")
_NOTICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_MODULE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_TITLE_MAX = 160
_BODY_MAX = 8000
_SUMMARY_MAX = 200
_NOTE_MAX = 300
_SOURCE_LABEL_MAX = 120
_URL_MAX = 2048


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
                      "{when}、まちそいが数分間使えなくなります。予定が変わったときは、もう一度お知らせします。",
                      everyone=True),
    "cancelled": Kind("取り消し", "", "{tag} への更新の予定を取り消しました",
                      "いまの版をそのまま使えます。", everyone=True),
    "missed": Kind("行われず", "", "{tag} への更新は予定の時間に行われませんでした",
                   "いまの版をそのまま使えます。", everyone=True),
    "returning": Kind("予定", "planned", "{tag} を元の版へ戻します",
                      "{when}、まちそいが数分間使えなくなります。", everyone=True),
    "undo_failed": Kind("戻せず", "warn", "{tag} を元の版へ戻せませんでした",
                        "まちそいを動かしているMacの端末で mcs update status を実行し、状況を確認してください。",
                        everyone=False, severity="important"),
    "updated": Kind("更新済み", "done", "{tag} に更新しました",
                    "変わったことを「システムのお知らせ」で確認できます。", everyone=True),
    "failed": Kind("更新できず", "warn", "{tag} への更新を行えませんでした",
                   "まちそいを動かしているMacの端末で mcs update status を実行し、状況を確認してください。",
                   everyone=False, severity="important"),
    "rolled_back": Kind("元に戻した", "warn", "{tag} から元の版へ戻しました",
                        "この更新で増えた機能は使えなくなっています。", everyone=True),
    "policy_change": Kind("制度・運用", "info", "{title}", "{summary}", everyone=True),
    "usage_guide": Kind("使い方の案内", "info", "{title}", "{summary}", everyone=True),
    "maintenance": Kind("メンテナンス", "warn", "{title}", "{summary}", everyone=True, severity="important"),
    "office_notice": Kind("事業所向け", "", "{title}", "{summary}", everyone=True),
}


def safe_https_url(value) -> str | None:
    """Accept only an https:// URL with a domain host and no credentials, whitespace, or control chars."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > _URL_MAX or _CONTROL_OR_SPACE_RE.search(cleaned):
        return None
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() != "https" or parsed.username is not None or parsed.password is not None:
        return None
    host = parsed.hostname
    if not host or not _HOSTNAME_RE.fullmatch(host):
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    return cleaned


def _parse_iso_date(value) -> tuple[str, date] | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not _ISO_DATE_RE.fullmatch(cleaned):
        return None
    try:
        return cleaned, date.fromisoformat(cleaned)
    except ValueError:
        return None


def _date_start_ts(day: date) -> float:
    return datetime(day.year, day.month, day.day, tzinfo=JST).timestamp()


def _date_end_ts(day: date) -> float:
    return (datetime(day.year, day.month, day.day, tzinfo=JST) + timedelta(days=1)).timestamp()


def _compact_text(text: str, limit: int) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


def _clean_plain_text(value, *, max_len: int, multiline: bool = False) -> str | None:
    if not isinstance(value, str) or "\x00" in value:
        return None
    cleaned = value.replace("\r\n", "\n").replace("\r", "\n").strip() if multiline else " ".join(value.split())
    if len(cleaned) > max_len:
        return None
    return cleaned


def _parse_bundled_notice(raw, *, strict_url: bool = False) -> tuple[dict | None, str | None]:
    """Validate one bundled notice entry. Body and title stay plain text; HTML is never interpreted."""
    if not isinstance(raw, dict):
        return None, "entry_not_object"
    notice_id = raw.get("id")
    if not isinstance(notice_id, str) or not _NOTICE_ID_RE.fullmatch(notice_id):
        return None, "invalid_id"
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in BUNDLED_KINDS:
        return None, "invalid_kind"
    status = raw.get("status", "active")
    if not isinstance(status, str) or status not in NOTICE_STATUSES:
        return None, "invalid_status"
    title = _clean_plain_text(raw.get("title"), max_len=_TITLE_MAX, multiline=False)
    if not title:
        return None, "invalid_title"
    raw_body = raw.get("body", "" if status == "retracted" else None)
    body = _clean_plain_text(raw_body, max_len=_BODY_MAX, multiline=True)
    if body is None or (status != "retracted" and not body):
        return None, "invalid_body"
    published = _parse_iso_date(raw.get("published_on"))
    if published is None:
        return None, "invalid_published_on"
    published_on, published_date = published
    effective_on = None
    if raw.get("effective_on") not in (None, ""):
        parsed_eff = _parse_iso_date(raw.get("effective_on"))
        if parsed_eff is None:
            return None, "invalid_effective_on"
        effective_on = parsed_eff[0]
    expires_on, expires_date = None, None
    if raw.get("expires_on") not in (None, ""):
        parsed_exp = _parse_iso_date(raw.get("expires_on"))
        if parsed_exp is None or parsed_exp[1] < published_date:
            return None, "invalid_expires_on"
        expires_on, expires_date = parsed_exp
    updated_date = None
    if raw.get("updated_on") not in (None, ""):
        parsed_upd = _parse_iso_date(raw.get("updated_on"))
        if parsed_upd is None or parsed_upd[1] < published_date:
            return None, "invalid_updated_on"
        updated_date = parsed_upd[1]
    raw_modules = raw.get("modules", [])
    if raw_modules is None:
        raw_modules = []
    if not isinstance(raw_modules, list):
        return None, "invalid_modules"
    modules = []
    for mod in raw_modules:
        if not isinstance(mod, str) or not _MODULE_NAME_RE.fullmatch(mod):
            return None, "invalid_modules"
        if mod not in modules:
            modules.append(mod)
    everyone = raw.get("everyone", KINDS[kind].everyone)
    if type(everyone) is not bool:
        return None, "invalid_everyone"
    default_severity = "info" if status == "retracted" else KINDS[kind].severity
    severity = raw.get("severity") or default_severity
    if not isinstance(severity, str) or severity not in NOTICE_SEVERITIES:
        return None, "invalid_severity"
    status_note = None
    if raw.get("status_note") not in (None, ""):
        status_note = _clean_plain_text(raw.get("status_note"), max_len=_NOTE_MAX, multiline=False)
        if not status_note:
            return None, "invalid_status_note"
    source_label = None
    if raw.get("source_label") not in (None, ""):
        source_label = _clean_plain_text(raw.get("source_label"), max_len=_SOURCE_LABEL_MAX, multiline=False)
        if not source_label:
            return None, "invalid_source_label"
    source_url = None
    if raw.get("source_url") not in (None, ""):
        source_url = safe_https_url(raw.get("source_url"))
        if source_url is None and strict_url:
            return None, "invalid_source_url"
    return {
        "id": notice_id, "kind": kind, "status": status, "title": title, "body": body,
        "published_on": published_on, "published_date": published_date,
        "effective_on": effective_on, "expires_on": expires_on, "expires_date": expires_date,
        "updated_date": updated_date, "modules": tuple(modules), "everyone": everyone,
        "severity": severity, "status_note": status_note,
        "source_url": source_url, "source_label": source_label,
    }, None


def validate_bundled_notices(doc) -> list[str]:
    """Validate a parsed system_notices.json document; returns a list of errors (empty means valid)."""
    if not isinstance(doc, dict) or doc.get("format") != 1 or not isinstance(doc.get("notices"), list):
        return ["invalid_document"]
    errors = []
    seen_ids = set()
    for index, raw in enumerate(doc["notices"]):
        parsed, err = _parse_bundled_notice(raw, strict_url=True)
        if err is not None:
            errors.append(f"notices[{index}]: {err}")
            continue
        if parsed["id"] in seen_ids:
            errors.append(f"notices[{index}]: duplicate_id:{parsed['id']}")
        seen_ids.add(parsed["id"])
    return errors


@lru_cache(maxsize=4)
def _read_bundled_notices(path: str, signature) -> tuple[dict, ...]:
    """Read and validate the bundled notices file once per file signature, without following symlinks."""
    size = signature[-1]
    if size > NOTICES_LIMIT:
        raise ValueError("notices_too_large")
    raw, opened = safe_io.read_regular_nofollow(path, size, ValueError, with_stat=True)
    if len(raw) != size or signature != _signature(opened):
        raise ValueError("notices_changed")
    doc = json.loads(raw.decode("utf-8"))
    if not isinstance(doc, dict) or doc.get("format") != 1 or not isinstance(doc.get("notices"), list):
        raise ValueError("invalid_notices_document")
    parsed_items = []
    seen_ids = set()
    for entry in doc["notices"]:
        parsed, err = _parse_bundled_notice(entry, strict_url=False)
        if err is not None or parsed["id"] in seen_ids:
            continue
        seen_ids.add(parsed["id"])
        parsed_items.append(parsed)
    return tuple(parsed_items)


def _resolved_enabled_modules(server=None, cfg=None, cfg_state="read") -> frozenset[str] | None:
    """The valid enabled non-core module names, or None when the configuration cannot be resolved."""
    registry = getattr(server, "homecare_registry", None)
    if registry is not None:
        return frozenset(m.name for m in registry.modules if getattr(m, "name", None) and m.name != "core")
    if cfg is None:
        cfg, cfg_state = mcs_util.config_read_state()
    if cfg_state != "read":
        return None
    import homecare_catalog
    try:
        return frozenset(homecare_catalog.configured(cfg))
    except ValueError:
        return None


def _enabled_modules(server=None, cfg=None, cfg_state="read") -> frozenset[str]:
    """Enabled non-core home-care module names for display; an invalid configuration enables none."""
    return _resolved_enabled_modules(server, cfg, cfg_state) or frozenset()


def _bundled_items(checkout: str, *, now: float, enabled_modules: frozenset[str],
                   notices_path: str | None = None) -> list[dict]:
    """Repository-bundled notices active at ``now`` for ``enabled_modules`` (offline, no central server)."""
    path = os.fspath(notices_path) if notices_path is not None else os.path.join(checkout, NOTICES_RELPATH)
    try:
        entries = _read_bundled_notices(path, _signature(os.stat(path, follow_symlinks=False)))
    except (OSError, ValueError, TypeError):
        return []
    out = []
    for entry in entries:
        pub_ts = _date_start_ts(entry["published_date"])
        if now < pub_ts:
            continue
        if entry["expires_date"] is not None and now >= _date_end_ts(entry["expires_date"]):
            continue
        if entry["modules"] and not (enabled_modules & frozenset(entry["modules"])):
            continue
        at = pub_ts
        if entry["updated_date"] is not None:
            upd_ts = _date_start_ts(entry["updated_date"])
            if upd_ts <= now:
                at = max(at, upd_ts)
        status = entry["status"]
        meta = KINDS[entry["kind"]]
        key = f"sysnotice:{entry['kind']}:{entry['id']}" + ("" if status == "active" else f":{status}")
        base_summary = _compact_text(entry["body"], _SUMMARY_MAX) if entry["body"] else ""
        if status == "retracted":
            summary = f"【取消】{entry['status_note']}" if entry["status_note"] else "【取消】このお知らせは取り消されました。"
        elif status == "corrected":
            prefix = f"【訂正】{entry['status_note']} " if entry["status_note"] else "【訂正】"
            summary = _compact_text(prefix + base_summary, _SUMMARY_MAX)
        else:
            eff_prefix = f"適用日: {entry['effective_on']} " if entry["effective_on"] else ""
            summary = _compact_text(eff_prefix + base_summary, _SUMMARY_MAX)
        out.append({
            "key": key, "kind": entry["kind"], "label": meta.label, "tone": meta.tone,
            "tag": None, "at": at, "title": entry["title"], "summary": summary,
            "body": entry["body"], "everyone": entry["everyone"], "severity": entry["severity"],
            "url": entry["source_url"], "source_url": entry["source_url"], "source_label": entry["source_label"],
            "notice_id": entry["id"], "published_on": entry["published_on"],
            "effective_on": entry["effective_on"], "expires_on": entry["expires_on"],
            "status": status, "status_note": entry["status_note"], "modules": list(entry["modules"]),
        })
    return out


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


def _announcements(data_dir, now, *, modules=None, notices_path=None) -> dict:
    """``items`` for every reader and before the list is cut to its length."""
    now_ts = time.time() if now is None else now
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
    enabled = (frozenset(m for m in modules if isinstance(m, str) and m and m != "core")
               if modules is not None else _enabled_modules())
    found += _bundled_items(checkout, now=now_ts, enabled_modules=enabled, notices_path=notices_path)
    # What can be done next stays first; the rest is history.
    found.sort(key=lambda item: (
        item["kind"] not in ("scheduled", "returning", "available"),
        item["kind"] == "available",
        -item["at"],
        item["key"],
    ))
    return {"offer": offer["state"], "checked_at": offer.get("checked_at"), "readable": readable, "items": found}


def _listed(found, everyone) -> list[dict]:
    """The announcements one page lists. A run of failures only managers see takes no place from an update
    everybody is told about: the managers' page keeps those as well."""
    shared = [item for item in found if item["everyone"]][:HISTORY]
    return shared if everyone else [item for place, item in enumerate(found) if place < HISTORY or item in shared]


def items(data_dir, *, now=None, everyone=False, modules=None, notices_path=None) -> dict:
    """{"offer": state, "checked_at", "readable", "items"} from the saved check, update journal, and bundled notices.
    ``everyone`` keeps what all staff may see; otherwise the list is the one for those who decide."""
    answer = _announcements(data_dir, now, modules=modules, notices_path=notices_path)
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
    cfg, cfg_state = mcs_util.config_read_state()
    modules = _resolved_enabled_modules(server, cfg, cfg_state)
    if modules is None:
        return 0
    fresh = [item for item in items(data_dir, now=now, modules=modules)["items"]
             if item.get("latest", True) and now - item["at"] <= NOTIFY_WITHIN_S]
    if not fresh:
        return 0
    # Unreadable settings mean no known developers: announcements go on, developer rights stay closed.
    return homecare_notifications.sync_system_notices(
        db, fresh, managers=developer_staff(cfg, getattr(server, "homecare", None)), now=now)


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
        cfg, cfg_state = mcs_util.config_read_state()
        modules = _enabled_modules(server, cfg, cfg_state)
        developer = user is not None and user["staff_id"] in developer_staff(cfg, server.homecare)
        manager = user is None or bool(user.get("admin")) or developer
        answer = items(data_dir, everyone=not manager, modules=modules)
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "status_unavailable")
        return
    shown = []
    for item, versions in zip(answer["items"], _versions(answer["items"], data_dir), strict=True):
        row = {
            **{key: item[key] for key in ("key", "kind", "label", "tone", "tag", "at", "title", "summary", "url")},
            "versions": versions,
            "rolled_back": item.get("offer", {}).get("rolled_back", False),
            "manage": developer and item["kind"] in ("available", "scheduled", "returning", "undo_failed"),
        }
        if item["kind"] in BUNDLED_KINDS:
            for key in ("notice_id", "body", "published_on", "effective_on", "expires_on",
                        "status", "status_note", "modules", "source_url", "source_label"):
                row[key] = item.get(key)
        shown.append(row)
    answer = {**answer, "items": shown}
    if not manager:                     # what is on offer is for the people who decide
        answer.update(offer=None, checked_at=None)
    if server.tailnet_host and not handler._audit("view", "system_news", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, answer)
