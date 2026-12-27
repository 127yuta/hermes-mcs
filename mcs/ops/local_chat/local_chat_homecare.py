"""まちそいの在宅記録 API（api/hc/）と職員セッションを扱い、MCS 患者に触れる応答を閲覧記録へ残す。"""
import functools
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import sys
from contextlib import closing, contextmanager, nullcontext
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs

from mcs_view import View
from access_log import AccessLogError
import homecare_api
import homecare_audio_retention
import homecare_contacts
import homecare_links
import homecare_mcs_import
import patient_channels
from patient_context_view import participant_posts, professional_posts
from project_metadata_view import directory_rosters
from self_identity import is_own_station_message, latest_self_profile
import homecare_notifications
import homecare_outputs
import homecare_devices
import homecare_sessions
import homecare_settings
import homecare_store
import homecare_write_requests
import homecare_visits
from homecare_visits import SITE_TIME
import followup_items
import followup_queue
import local_chat_access
import local_chat_view
import notify_levels
from snapshot_access import table_exists

# The __Host- prefix makes browsers refuse this name from any other host of the tailnet (ts.net names are
# same-site), so a sibling device cannot plant a value that shadows the real session.
SESSION_COOKIE = "__Host-mcs_staff_session"
UNLOCK_COOKIE = "__Host-mcs_unlocked"
# Sessions issued before the prefix stay valid until they expire; the prefixed name always wins.
LEGACY_SESSION_COOKIE = "mcs_staff_session"


def one_param(params, name, default=None):
    """The single value of ``name`` popped from parsed query ``params``; a repeated name is refused."""
    values = params.pop(name, [default])
    if len(values) != 1:
        raise ValueError("bad_arguments")
    return values[0]


def body_length(handler, limit):
    """Accept only a bounded ASCII decimal length for a JSON write or file upload."""
    raw = handler.headers.get("Content-Length", "")
    if not raw.isascii() or not raw.isdigit():
        handler._send(411)
        return None
    # No upload uses more than ten digits. Never pass an unbounded header to int().
    if len(raw) > 10 or int(raw) > limit:
        handler._send(413)
        return None
    return int(raw)


# The publisher's success marker beside the published copy (maintenance.SNAPSHOT_SIG_NAME). Its
# ``published_at`` is only written by a successful publish and kept by a failed retry.
PUBLISH_MARKER = ".publish-sig.json"


def snapshot_unpublished(snapshot):
    """True only before the first collection snapshot was published at ``snapshot``: no copy is there and the
    publisher's marker beside it records no publish. A copy that vanished after a publish, or a marker that
    cannot be read, is not the first day, so MCS reads keep failing closed."""
    if not snapshot:
        return True
    path = Path(snapshot)
    if path.is_file():
        return False
    try:
        marker = json.loads((path.parent / PUBLISH_MARKER).read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        return False
    published = marker.get("published_at") if isinstance(marker, dict) else None
    return type(published) not in (int, float)


def before_first_collection(server):
    """True before the first collection: no live ledger was created and no snapshot was ever published.
    An unreadable or vanished ledger after that is a fault, not the first day."""
    live_path = getattr(server, "live_ledger", None)
    return (live_path is not None and not os.path.lexists(live_path)
            and snapshot_unpublished(getattr(server, "snapshot", None)))


_PATIENTS_CACHE_LOCK = threading.Lock()
_PATIENTS_CACHE: dict[tuple, list[dict]] = {}


def _snapshot_signature(snapshot, allowed):
    resolved = Path(snapshot).resolve()
    st = resolved.stat()
    scope_key = None if allowed is None else tuple(sorted(allowed))
    return (str(resolved), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size, scope_key)


class PatientImport:
    """Observe published snapshots from the server loop, independently of browser sessions.

    The same loop, at start and then hourly, deletes expired resend answers (they may name a patient),
    so they go after a day even when no one registers anything."""

    def __init__(self, server):
        self.server = server
        self.signature = None
        self.lock = threading.Lock()
        self.recheck = threading.Event()
        self.next_check = 0
        self.next_expiry = 0
        self.request_retry_at = 0
        self.request_failed = False
        self.state = {"state": "waiting"}

    def refresh(self, *, on_request=False):
        """A new publication can precede the next background tick. Check before combining the stores."""
        server = self.server
        if server.homecare is None or server.read_only:
            return
        if not on_request and time.monotonic() < self.next_check:
            return
        if on_request and self.request_failed and time.monotonic() < self.request_retry_at:
            raise sqlite3.OperationalError("patient_import_unavailable")
        if not self.lock.acquire(blocking=on_request):
            return
        try:
            self._sync(on_request)
            if not on_request:
                self._expire_write_requests()
        finally:
            self.lock.release()

    def _expire_write_requests(self):
        now = time.monotonic()
        if now < self.next_expiry:
            return
        self.next_expiry = now + 3600
        server = self.server
        try:
            with closing(homecare_store.connect(server.homecare, server.homecare_registry.modules)) as db:
                db.execute("PRAGMA busy_timeout=250")
                homecare_write_requests.prune(db)
        except (OSError, sqlite3.Error, RuntimeError):
            # A busy or unavailable ledger is tried again soon; keyed creates also prune before every lookup.
            self.next_expiry = now + 60

    def _sync(self, on_request):
        server = self.server
        if not on_request:
            self.next_check = time.monotonic() + 5
        published = False
        try:
            signature = _snapshot_signature(server.snapshot, server.allowed)
            if signature == self.signature and (on_request or not self.recheck.is_set()):
                return
            self.recheck.clear()
            with closing(View(server.snapshot)) as view:
                published = True
                rows = patient_channels.rooms(view.db, server.allowed)
                generation = view.meta["generation_id"]
            registry = server.homecare_registry
            with closing(homecare_store.connect(server.homecare, registry.modules)) as db:
                # A busy ledger must not make a listener unresponsive. Retry on the next pass.
                db.execute("PRAGMA busy_timeout=250")
                with homecare_store.transaction(db):
                    counts = homecare_mcs_import.sync(db, rows, registry=registry, generation=generation,
                                                      allowed=server.allowed)
                    # An atomic publication during import must not associate the new data with the
                    # old file. Inside the same write transaction, a publication that overtook this
                    # import rolls the registration back instead of committing patients the newer
                    # generation may already make ambiguous.
                    if signature != _snapshot_signature(server.snapshot, server.allowed):
                        raise sqlite3.OperationalError("publication_changed")
            _remember_patients(signature, rows)
            self.signature = signature
            self.request_failed = False
            self.request_retry_at = 0
            self.state = {"state": "ready", **counts}
            recorder = getattr(server, "record_import_outcome", None)
            if callable(recorder):
                recorder(True)
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            # Never expose an exception, source path, chart ID or patient in service logs.
            self.signature = None
            if on_request:
                self.request_failed = published
                self.request_retry_at = time.monotonic() + 5
            self.state = {"state": "unavailable"}
            recorder = getattr(server, "record_import_outcome", None)
            if callable(recorder):
                recorder(False)
            # The local register also operates before the first MCS publication.
            # Never combine a newer, readable snapshot with an older association.
            if on_request and published:
                raise sqlite3.OperationalError("patient_import_unavailable") from None


def refresh_import(server):
    """Check an installed watcher before a request combines patient and MCS records."""
    watcher = getattr(server, "patient_import", None)
    if watcher is not None:
        watcher.refresh(on_request=True)


@contextmanager
def directory_snapshot(path):
    """Read the links, holds and related patient records at the same ledger revision."""
    if path is None:
        yield None
        return
    with closing(homecare_store.connect_readonly(path)) as db, homecare_store.read_snapshot(db):
        yield db


def channel_exclusions(path, *, view, allowed, project=None):
    """Consult the same decisions for the native MCS reader and the care-board directory."""
    if path is None:
        return set()
    with directory_snapshot(path) as db:
        rooms = patient_channels.rooms(view.db, allowed, project=project)
        scope = {row["project_id"] for row in rooms} if project is not None else allowed
        held = homecare_links.unavailable_sources(db, rooms=rooms, allowed=scope)
        # All witnesses to this chart have already been included by rooms(project=...).
        focus = tuple(scope) if project is not None and len(scope) <= 2 else ()
        return homecare_links.separate_projects(db, unavailable=held, projects=focus)


def _remember_patients(signature, rows):
    """Prepare the existing scoped directory at publication time. Keep only the latest version for that path/scope."""
    if signature is None:
        return
    prepared = [dict(row) for row in rows]
    with _PATIENTS_CACHE_LOCK:
        for key in list(_PATIENTS_CACHE):
            if key[0] == signature[0] and key[-1] == signature[-1]:
                del _PATIENTS_CACHE[key]
        if len(_PATIENTS_CACHE) >= 32:
            _PATIENTS_CACHE.clear()
        _PATIENTS_CACHE[signature] = prepared


def mcs_patients(snapshot, allowed):
    if snapshot_unpublished(snapshot):
        return []
    sig = None
    try:
        sig = _snapshot_signature(snapshot, allowed)
    except OSError:
        sig = None
    if sig is not None:
        with _PATIENTS_CACHE_LOCK:
            cached = _PATIENTS_CACHE.get(sig)
            if cached is not None:
                return [dict(row) for row in cached]
    view = View(snapshot)
    try:
        rows = local_chat_view.patient_names(view, allowed)
    finally:
        view.close()
    if sig is not None and sig == _snapshot_signature(snapshot, allowed):
        _remember_patients(sig, rows)
    return rows


def mcs_activity(snapshot, allowed, project_ids=None, *, homecare_db=None):
    """Metadata-only recent posting activity of the requested in-scope MCS rooms, never post bodies."""
    requested = None if project_ids is None else {project for project in project_ids if type(project) is int}
    if requested is not None and not requested:
        return []
    if snapshot_unpublished(snapshot):
        return []
    view = View(snapshot)
    try:
        since = view.meta["generated_at"] - 30 * 86400
        rows = view.db.execute(
            "SELECT project_id,patient_name,project_type,fetch_state,history_floor FROM patients ORDER BY project_id").fetchall()
        visible = [dict(row) for row in rows
                   if (allowed is None or row["project_id"] in allowed)
                   and (requested is None or row["project_id"] in requested)]
        held = (homecare_links.unavailable_sources(homecare_db, mcs_db=view.db, allowed=allowed)
                if homecare_db is not None else set())
        projects = {row["project_id"] for row in visible} - held
        activity = {row["project_id"]: {**row, "posts": 0, "professions": [], "window_days": 30}
                    for row in visible}
        for project in held.intersection(activity):
            activity[project]["on_hold"] = True
        if not projects:
            return list(activity.values())
        marks = ",".join("?" for _ in projects)
        count_params = [since, view.meta["generated_at"], *sorted(projects)]
        professions, unknown = {}, set()
        for row in view.db.execute(
                "SELECT project_id,profession,COUNT(*) AS posts FROM messages WHERE posted_at_ts>=? AND posted_at_ts<? "
                "AND body_state IS NOT 'deleted' AND project_id IN (" + marks + ") GROUP BY project_id,profession",
                count_params):
            if row["project_id"] not in projects:
                continue
            activity[row["project_id"]]["posts"] += row["posts"]
            # One post may name several professions ("薬剤師, ケアマネジャー"); a post without one
            # leaves the room's mix unknown rather than narrowing it to the known ones.
            names = {" ".join(name.split()) for name in str(row["profession"] or "").split(",")}
            names.discard("")
            if not names:
                unknown.add(row["project_id"])
            professions.setdefault(row["project_id"], set()).update(names)
        for project_id, row in activity.items():
            row["professions"] = sorted(professions.get(project_id, ()))
            row["profession_unknown_posts"] = project_id in unknown
        return list(activity.values())
    finally:
        view.close()


def _first_seen(view, projects):
    """When this system first stored a post of each room. The moment a room was recognized is not kept."""
    return dict(view.db.execute(
        "SELECT project_id,min(first_seen) FROM messages WHERE project_id IN (SELECT value FROM json_each(?)) "
        "GROUP BY project_id", (json.dumps(projects),)).fetchall())


def _notify_changes(view, projects):
    """Recorded levels by room; a snapshot from before the levels existed has none."""
    return notify_levels.current_changes(view.db, projects) if table_exists(view.db, "patient_notify_levels") else {}


def quiet_rooms(db, view, allowed, *, days, today=None):
    """Personal rooms whose last post is at least ``days`` old, with no planned visit and not yet digest-only.

    Both rooms of one patient's channel must be quiet. A room that is not fully fetched, that has a post without a
    date, or whose sibling is outside the launch scope proves nothing: it is counted apart and never listed. Rooms that
    staff linked on their own are no one's sibling. The age is measured from this snapshot."""
    rooms = {row["project_id"]: row for row in patient_channels.rooms(view.db, allowed)
             if patient_channels.eligible(row)}
    pairs = homecare_links.snapshot_pairs(db, list(rooms.values()), allowed=allowed)[2]
    # Only that a chart has a room out of sight is used here. Its number and name are never answered.
    alone = homecare_links.standalone_rooms(db)
    hidden = set() if allowed is None else set(patient_channels.chart_index(
        row for row in patient_channels.rooms(view.db, None)
        if row["project_id"] not in allowed and row["project_id"] not in alone and patient_channels.eligible(row)))
    source = ("SELECT project_id,latest_at FROM patient_message_stats" if table_exists(view.db, "patient_message_stats")
              else "SELECT project_id,max(posted_at_ts) FROM messages GROUP BY project_id")
    latest = dict(view.db.execute(source).fetchall())
    undated = {row[0] for row in view.db.execute("SELECT DISTINCT project_id FROM messages WHERE posted_at_ts IS NULL")}
    levels = _notify_changes(view, sorted(rooms))
    people = {}
    for row in homecare_links.reserved_rows(db):
        people.setdefault(row["project_id"], set()).add(row["patient_id"])
    cutoff = view.meta["generated_at"] - days * 86400
    result = {"days": days, "rooms": [], "unfetched": 0, "undated": 0, "unpaired": 0}
    found = []
    for project in rooms:
        ids = list(pairs.get(project, (project,)))
        if ids[0] != project:
            continue
        if any(rooms[pid].get("fetch_state") != "complete" or rooms[pid].get("fetch_reason") for pid in ids):
            result["unfetched"] += 1
        elif any(latest.get(pid) is None or pid in undated for pid in ids):
            result["undated"] += 1
        elif max(latest[pid] for pid in ids) <= cutoff:
            change = [pid for pid in ids if pid not in levels or levels[pid][1] != "digest_only"]
            if change:
                found.append((ids, change, sorted(set().union(*(people.get(pid, ()) for pid in ids)))))
    planned = homecare_visits.next_planned_dates(db, today or homecare_visits.site_today(),
                                                sorted({patient for _, _, patients in found for patient in patients}))
    for ids, change, patients in found:
        if not planned.keys().isdisjoint(patients):
            continue
        if any(pid not in alone and rooms[pid].get("karte_id") in hidden for pid in ids):
            result["unpaired"] += 1
        else:
            result["rooms"].append({
                "project_id": ids[0], **({"project_ids": ids} if len(ids) > 1 else {}), "change_ids": change,
                "patient_name": homecare_links.channel_name(rooms, ids), "patient_ids": patients,
                "latest_at": max(latest[pid] for pid in ids),
                "notify_levels": {str(pid): levels[pid][1] for pid in change if pid in levels}})
    result["rooms"].sort(key=lambda row: (row["latest_at"], row["project_id"]))
    return result


def with_room_facts(db, registry, snapshot, allowed, result):
    """Add what only the snapshot knows to the linking screen: first stored posts, notification levels, quiet rooms."""
    if snapshot_unpublished(snapshot):
        return {**result, "quiet": None}
    days = homecare_settings.value(db, registry, "core.patients.quiet_days")
    with closing(View(snapshot)) as view:
        listed = [*result["rooms"], *result["waiting"]]
        ids = sorted({pid for row in listed for pid in row.get("project_ids") or [row["project_id"]]})
        seen, levels = _first_seen(view, ids), _notify_changes(view, ids)
        for row in listed:
            own = row.get("project_ids") or [row["project_id"]]
            row["first_seen_at"] = min((seen[pid] for pid in own if seen.get(pid) is not None), default=None)
            row["notify_levels"] = {str(pid): levels[pid][1] for pid in own if pid in levels}
        return {**result, "quiet": None if days is None else quiet_rooms(db, view, allowed, days=days)}


def _related_rooms(view, allowed, projects):
    """Include every visible witness that could make an existing chart ambiguous."""
    by_id = {row["project_id"]: row for pid in projects
             for row in patient_channels.rooms(view.db, allowed, project=pid)}
    return by_id.values()


def sheet_reader(snapshot, allowed, *, pinned=None, record_access=None):
    """Pin the published room identities and the sheet's MCS cards to one read-only view."""
    @contextmanager
    def read(projects):
        with (closing(View(snapshot)) if pinned is None else nullcontext(pinned)) as view:
            def render(link, *, timeline=False, latest=False, cursor=None, section=None, page=None,
                       part=None, source=None, message=None, review=False):
                from patient_brief import VISIT_SECTIONS
                project, since = link["project_id"], link["since"]
                ids = tuple(link.get("project_ids", [project]))
                if allowed is not None and not set(ids).issubset(allowed):
                    raise ValueError("project_not_allowed")
                # A held or independently linked sibling must never widen a single-room sheet.
                scope = frozenset(ids)
                if patient_channels.view_projects(view, scope, project) != ids:
                    raise ValueError("project_not_allowed")
                if review:
                    return local_chat_view.care_review(view, scope, project)
                if timeline:
                    return local_chat_view.read(view, scope, "timeline", project, cursor=cursor, latest=latest)
                if part is not None:
                    # A post id from the other half of a merged channel must not redirect this read.
                    local_chat_view.require_project(source, scope)
                    if part == "visit-cause":
                        if record_access and not record_access(source):
                            raise AccessLogError("access_log_unavailable")
                        return view.db.execute("SELECT 1 FROM messages WHERE project_id=? AND message_id=? "
                                               "AND body_state IS NOT 'deleted'", (source, message)).fetchone() is not None
                    if len(ids) > 1 or part == "original":
                        view._require_message(source, message)
                    if part == "original":
                        return
                    if part == "meds":
                        return local_chat_view.panel(view, scope, source, part, page=page, message_id=message)
                    return local_chat_view.read(view, scope, part, source, message_id=message, cursor=cursor)
                # Only the ledger's verified comparison can change the visit label on the initial and later pages.
                since_label = "前回の指導記録" if link.get("from_guidance") else "前回の訪問"
                if section is None:
                    return local_chat_view.brief(view, scope, project, since=since, since_label=since_label)
                if section not in (*VISIT_SECTIONS, "signals"):
                    raise ValueError("bad_arguments")
                return local_chat_view.panel(view, scope, project, section, page=page,
                                             since=None if section == "signals" else since, since_label=since_label)

            yield _related_rooms(view, allowed, projects), render
    return read


def _directory_projects(db, view, allowed, projects):
    # Check all visible siblings before narrowing to the selected ledger patients.
    rooms = patient_channels.rooms(view.db, allowed)
    identified, _ = patient_channels.charts(rooms)
    held = homecare_links.unavailable_sources(db, rooms=rooms, allowed=allowed, identified=identified)
    return {room["project_id"]: room for chart in identified.values() for room in chart
            if room["project_id"] not in held and (projects is None or room["project_id"] in projects)}


def _directory_generation(source):
    """A previously published comparison cannot outlive its account or the collection opt-in."""
    import mcs_account
    from mcs_util import DB, load_config_checked
    from member_epoch import matches
    from member_observations import account_generation
    cfg = load_config_checked(wait=False)
    if not cfg or cfg.get("care_team_metadata") is not True or not matches(source, DB):
        return ""
    return account_generation(mcs_account.resolve_account(cfg)[0]) or ""


def professional_reader(db, snapshot, allowed, *, record_access=None, record_rooms=None):
    """Open a single publication for the visible rooms, without reading message bodies."""
    @contextmanager
    def read(projects, *, directory=None):
        with closing(View(snapshot)) as view:
            if directory:
                rooms = _directory_projects(db, view, allowed, projects)
                visible = sorted(rooms)
            else:
                requested = set(projects) if allowed is None else set(projects).intersection(allowed)
                rooms = _related_rooms(view, allowed, requested)
                eligible = {room["project_id"] for room in rooms
                            if room["project_id"] in requested and patient_channels.eligible(room)}
                held = homecare_links.unavailable_sources(db, rooms=rooms, allowed=requested)
                visible = [pid for pid in projects if pid in eligible and pid not in held]
            if visible and record_rooms is not None:
                if not record_rooms(visible):
                    raise AccessLogError("access_log_unavailable")
            elif record_access and not all(record_access(project) for project in visible):
                raise AccessLogError("access_log_unavailable")
            own_id, colleagues = view._identity()
            own = colleagues.union((own_id,))
            if directory == "team":
                profile = latest_self_profile(view.db)
                from mcs_util import DB
                from member_epoch import contact_epoch
                profile["directory_generation"] = _directory_generation(view.db)
                epoch = contact_epoch(view.db, DB)
                profile["contact_epoch"] = (epoch, profile["directory_generation"]) if epoch else None
                yield visible, view.db, rooms, own, profile
            elif directory == "roles":
                yield visible, directory_rosters(view.db, rooms, now=time.time(), generation=_directory_generation(view.db)), own, latest_self_profile(view.db)
            elif directory == "posts":
                yield visible, professional_posts(view.db, visible), own
            else:
                posts = ({**row, "project_id": project} for project in visible
                         for row in participant_posts(view.db, project, source_details=True))
                yield visible, posts, own
    return read


def room_posts_reader(db, snapshot, allowed, *, record_access=None):
    """The MCS-side reader for #706: posts of the room a patient is linked to, within a date range.

    Read-only over the published snapshot; any failure means 'missing', never a guess.
    """
    projects, recorded = None, set()
    generation, unavailable = None, None

    def read_posts(patient_id, since, until):
        nonlocal projects, generation, unavailable
        if projects is None:
            projects = homecare_links.personal_channels(homecare_links.current_rows(db), allowed=allowed)
        channel = projects.get(patient_id)
        if not channel:
            return {"state": "missing", "posts": []}
        for project in channel:
            if record_access and project not in recorded:
                if not record_access(project):
                    raise AccessLogError("access_log_unavailable")
                recorded.add(project)
        try:
            start = datetime.fromisoformat(since).replace(tzinfo=SITE_TIME)
            end = datetime.fromisoformat(until).replace(tzinfo=SITE_TIME) + timedelta(days=1)
            view = View(snapshot)
            try:
                if unavailable is None or generation != view.meta["generation_id"]:
                    unavailable = homecare_links.unavailable_sources(db, mcs_db=view.db, allowed=allowed)
                    generation = view.meta["generation_id"]
                partial = not unavailable.isdisjoint(channel)
                channel = [pid for pid in channel if pid not in unavailable]
                if not channel:
                    return {"state": "missing", "posts": []}
                # Restrict before paging. A busy room can have hundreds of *newer* posts.
                marks = ",".join("?" for _ in channel)
                since_ts = int(start.timestamp())
                covered = view.db.execute(
                    f"SELECT count(*) FROM patients WHERE project_id IN ({marks}) AND fetch_state='complete' "
                    "AND (history_floor=-1 OR history_floor BETWEEN 1 AND ?)", (*channel, since_ts)).fetchone()[0]
                incomplete = covered != len(channel) or view.db.execute(
                    f"SELECT 1 FROM messages WHERE project_id IN ({marks}) AND parent_id IS NULL AND posted_at_ts IS NULL "
                    "AND body_state!='deleted' LIMIT 1", channel).fetchone() is not None
                posts, cursor = [], None
                for _ in range(10):
                    page = view.read("timeline", project=channel[0], since=since_ts,
                                     channel_projects=tuple(channel) if len(channel) > 1 else (),
                                     until=int(end.timestamp()) - 1, cursor=cursor)
                    for item in page["items"]:
                        if item.get("body_state") == "deleted":
                            continue
                        if item.get("body_state") != "full" or item.get("body_complete") is False:
                            incomplete = True
                            continue
                        day = datetime.fromtimestamp(item["posted_at_ts"], SITE_TIME).date().isoformat()
                        posts.append({"id": item["message_id"], "project_id": item["project_id"], "date": day,
                                      "text": item.get("body_text") or "", "author": item.get("sender_name") or ""})
                    cursor = page.get("next_cursor")
                    if not cursor:
                        break
                return {"state": "partial" if partial or cursor or incomplete else "ok", "posts": posts}
            finally:
                view.close()
        except (OSError, sqlite3.Error, LookupError, ValueError, OverflowError, TypeError):
            return {"state": "missing", "posts": []}

    return read_posts


def contact_reader(server):
    """The care-ledger reader of contacts without a recorded reply, in the launch scope; None without a care ledger.

    Any failure means 'missing', never none.
    """
    if server.homecare is None:
        return None

    def read():
        try:
            with directory_snapshot(server.homecare) as db:
                patients = homecare_links.in_scope_patient_ids(db, server.allowed)
                return {"state": "ok", **homecare_contacts.open_followups(
                    db, server.homecare_registry, patients=patients, by_staff=True)}
        except (OSError, sqlite3.Error, LookupError, ValueError):
            return {"state": "missing", "items": [], "omitted": 0, "by_staff": {}}

    return read


# What the care-event read can leave out of a post it was asked about; the room is then only partly read.
_CARE_EVENT_GAPS = ("incomplete", "invalid_source", "oversize", "not_extracted", "not_recorded",
                    "unverified_extraction", "canonical_unconfirmed", "invalid_records")
_CARE_EVENT_WORDS = ("入院", "退院", "出院", "退去", "転居")
_CARE_EVENT_ERRORS = (OSError, sqlite3.Error, LookupError, ValueError, OverflowError, TypeError)


def care_event_reader(db, snapshot, allowed, *, record_access=None, pin_publication=None):
    """The MCS-side reader for #568: verified care events of the patients' own rooms, from the published snapshot.

    ``read(rooms, since, until)`` answers every patient of ``rooms`` with a state and the posts naming a stay; a room
    that cannot be read in full is 'partial' or 'missing', never empty. ``content_hash`` is a post's present version,
    ``content_hashes`` those of several ``(project, message)`` pairs, without the ones that cannot be read."""
    def read_room(mcs, project, start, end, own):
        import care_event_sources
        from mcs_util import load_config

        covered = mcs.execute("SELECT 1 FROM patients WHERE project_id=? AND fetch_state='complete' "
                              "AND (history_floor=-1 OR history_floor BETWEEN 1 AND ?)", (project, start)).fetchone()
        unread = mcs.execute("SELECT 1 FROM messages WHERE project_id=? AND body_state!='deleted' AND (posted_at_ts IS NULL "
                             "OR posted_at_ts>=? AND posted_at_ts<? AND body_state!='full') LIMIT 1",
                             (project, start, end)).fetchone()
        complete = covered is not None and unread is None
        words = " OR ".join("instr(body_text,?)>0" for _ in _CARE_EVENT_WORDS)
        rows = mcs.execute("SELECT message_id,posted_at_ts,sender_id,body_text,content_hash FROM messages WHERE project_id=? "
                           f"AND body_state='full' AND posted_at_ts>=? AND posted_at_ts<? AND ({words}) ORDER BY message_id",
                           (project, start, end, *_CARE_EVENT_WORDS)).fetchall()
        if not rows:
            return complete, []
        # The read takes the newest posts first: reach back only as far as the oldest post that names a stay.
        reach = mcs.execute("SELECT count(*) FROM messages WHERE project_id=? AND message_id>=?",
                            (project, rows[0]["message_id"])).fetchone()[0]
        limit = min(reach, care_event_sources._MAX_MESSAGES)
        found = care_event_sources.collect(mcs, project, cfg=load_config(), limit=limit)
        coverage = found["coverage"]
        if (coverage["state"] != "observed" or reach > limit or coverage["event_truncated"]
                or any(coverage[gap] for gap in _CARE_EVENT_GAPS)):
            complete = False
        posts = {row["message_id"]: {
            "id": row["message_id"], "project_id": project, "text": row["body_text"], "content_hash": row["content_hash"],
            "date": datetime.fromtimestamp(row["posted_at_ts"], SITE_TIME).date().isoformat(),
            "own_office": is_own_station_message(mcs, row["sender_id"], own=own), "events": []} for row in rows}
        for event in found["events"]:
            post, span = posts.get(event["message_id"]), event["span"]
            if post is None or span is None or event["content_hash"] != post["content_hash"]:
                continue
            post["events"].append({
                **{key: event[key] for key in ("kind", "subject", "status", "negated", "unverified")},
                "event_day": None if event["date_uncertain"] else event["event_day"],
                "event_type": (event.get("care_detail") or {}).get("event_type"), "quote": post["text"][span[0]:span[1]]})
        return complete, list(posts.values())

    def read(rooms, since, until):
        for project in dict.fromkeys(project for projects in rooms.values() for project in projects):
            if record_access and not record_access(project):
                raise AccessLogError("access_log_unavailable")
        found = {patient: {"state": "missing", "posts": []} for patient in rooms}
        try:
            start = int(datetime.fromisoformat(since).replace(tzinfo=SITE_TIME).timestamp())
            end = int((datetime.fromisoformat(until).replace(tzinfo=SITE_TIME) + timedelta(days=1)).timestamp())
            with closing(View(snapshot)) as view:
                unavailable = homecare_links.unavailable_sources(db, mcs_db=view.db, allowed=allowed)
                self_id, colleagues = view._identity()
                own = colleagues | {self_id} if self_id else colleagues  # known even without a roster
                for patient, projects in rooms.items():
                    states, posts = [], []
                    for project in projects:
                        try:
                            if project in unavailable or allowed is not None and project not in allowed:
                                raise ValueError("project_not_allowed")
                            complete, room = read_room(view.db, project, start, end, own)
                        except _CARE_EVENT_ERRORS:
                            states.append("missing")
                            continue
                        states.append("ok" if complete else "partial")
                        posts += room
                    if set(states) != {"missing"}:
                        found[patient] = {"state": "ok" if set(states) == {"ok"} else "partial", "posts": posts}
        except _CARE_EVENT_ERRORS:
            return {patient: {"state": "missing", "posts": []} for patient in rooms}
        return found

    def content_hashes(posts):
        found = {}
        try:
            with closing(View(snapshot)) as view:
                unavailable = homecare_links.unavailable_sources(db, mcs_db=view.db, allowed=allowed)
                for project, message in posts:
                    if project in unavailable or allowed is not None and project not in allowed:
                        continue
                    row = view.db.execute("SELECT content_hash FROM messages WHERE project_id=? AND message_id=? "
                                          "AND body_state='full'", (project, message)).fetchone()
                    if row:
                        found[project, message] = row[0]
        except _CARE_EVENT_ERRORS:
            return {}
        return found

    def content_hash(project, message):
        return content_hashes([(project, message)]).get((project, message))

    def patient_read(patient, reader, *, with_config=True, **options):
        """One checked publication for a patient's linked personal rooms, including when saving a choice."""
        import homecare_professionals
        from mcs_util import load_config

        signature = _snapshot_signature(snapshot, allowed)
        if pin_publication:
            pin_publication(signature)
        with closing(View(snapshot)) as view:
            rooms = local_chat_view.patient_names(view, allowed)
            requested = set(homecare_links.projects_of(db, patient))
            owners = homecare_professionals.verified_owners(
                db, {patient}, requested, allowed=allowed, mcs_patients=lambda: rooms)
            if not owners:
                return None
            for project in owners:
                if record_access and not record_access(project):
                    raise AccessLogError("access_log_unavailable")
            result = reader(view, tuple(sorted(owners)), cfg=load_config() if with_config else None, **options)
        if signature != _snapshot_signature(snapshot, allowed):
            raise homecare_store.Conflict("version_conflict")
        return result

    def patient_posts(patient, pairs=None, *, full=False):
        import patient_post_matching
        try:
            result = patient_read(patient, patient_post_matching.posts, pairs=pairs, full=full)
        except (OSError, sqlite3.Error):
            result = None
        return result or {"state": "missing", "posts": []}

    return SimpleNamespace(read=read, content_hash=content_hash, content_hashes=content_hashes,
                           patient_posts=patient_posts, patient_read=patient_read)


def identity_candidates(snapshot):
    """Observed external staff ids the administrator may copy into a verified identity."""
    if snapshot_unpublished(snapshot):
        return []
    view = View(snapshot)
    try:
        import homecare_identities
        import self_identity
        found = {}

        def add(kind, external_id, label, source):
            external = str(external_id or "").strip()
            if not external:
                return
            key = (kind, external)
            row = found.setdefault(key, {"kind": kind, "external_id": external, "label": None, "sources": set()})
            if label and not row["label"]:
                row["label"] = label
            row["sources"].add(source)

        for member in self_identity.latest_station_staff(view.db):
            sender = self_identity.normalize_sender_id(member.get("staff_id"))
            if sender is None:
                continue
            name = " ".join(str(member.get("name") or "").split())
            station = " ".join(str(member.get("station") or "").split())
            label = name + (f"（{station}）" if station else "")
            add("mcs_sender", sender, label or None, "mcs_roster")

        actors = set()
        for row in view.db.execute(
                "SELECT actor FROM notification_acknowledgements WHERE withdrawn_at IS NULL "
                "UNION SELECT owner FROM notification_triage WHERE owner IS NOT NULL "
                "UNION SELECT last_actor FROM notification_triage WHERE last_actor IS NOT NULL"):
            actors.add(row[0])
        for actor in actors:
            key = homecare_identities.actor_key(actor)
            if key is not None:
                add(key[0], key[1], None, "chat_observed")

        return [{**row, "sources": sorted(row["sources"])}
                for row in sorted(found.values(), key=lambda item: (item["kind"], item["external_id"]))]
    finally:
        view.close()




def identity_candidates_for(db, snapshot, actor):
    """Identity candidates for a resident administrator, or for the trusted local operator."""
    if actor is not None:
        row = db.execute("SELECT staff_id FROM staff WHERE staff_id=? AND active=1 AND admin=1", (actor,)).fetchone()
        if row is None:
            raise ValueError("admin_required")
    return identity_candidates(snapshot)


def followup_item_ids(snapshot, allowed, item_ids):
    """The listed follow-up item ids that the snapshot holds inside the launch scope."""
    view = View(snapshot)
    try:
        return followup_items.item_projects(view, allowed, item_ids)
    finally:
        view.close()


def _homecare_id(value):
    """The same positive-id interpretation as the ledger routes, or None."""
    from homecare_records import record_id
    try:
        return record_id(value)
    except (TypeError, ValueError):
        return None


def _ids(rows, *, channels=False):
    projects = []
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        value = row.get("project_id")
        project = _homecare_id(value if value is not None else row.get("project"))
        if project is not None:
            projects.append(project)
        if channels:
            projects.extend(pid for pid in row.get("project_ids") or () if _homecare_id(pid) is not None)
            projects.extend(pid for pid in row.get("decision_projects") or () if _homecare_id(pid) is not None)
    return projects


def _scope_tag(allowed):
    if allowed is None:
        return "all"
    ids = sorted(pid for pid in allowed if type(pid) is int and pid > 0)
    raw = ",".join(str(pid) for pid in ids).encode()
    return "s_" + hashlib.sha256(raw).hexdigest()[:16]


def _open_urgent_followups(view, allowed, *, after_cursor=None, batch_limit=100):
    """Page currently open urgent follow-up rows inside ``allowed`` past ``after_cursor`` (ts, item_id)."""
    if allowed is not None and not allowed:
        return [], False, after_cursor
    clauses = [
        "f.kind='urgent'",
        "f.closed_at IS NULL",
        "f.message_id IS NOT NULL",
        "COALESCE(m.body_state, '') != 'deleted'",
    ]
    args = []
    if allowed is not None:
        allowed_sorted = sorted(pid for pid in allowed if type(pid) is int and pid > 0)
        if not allowed_sorted:
            return [], False, after_cursor
        clauses.append(f"f.project_id IN ({','.join('?' for _ in allowed_sorted)})")
        args.extend(allowed_sorted)
    if after_cursor is not None:
        cur_ts, cur_item = float(after_cursor[0]), str(after_cursor[1] or "")
        clauses.append("(f.first_seen_at > ? OR (f.first_seen_at = ? AND f.item_id > ?))")
        args.extend([cur_ts, cur_ts, cur_item])
    # A failed read is not an empty page. Let sync_notifications retry this generation
    # without committing a cursor or caching its snapshot signature.
    rows = view.db.execute(
        "SELECT f.item_id, f.project_id, f.message_id, f.first_seen_at, "
        "m.sender_id, m.sender_name, m.body_text, m.body_state, p.patient_name "
        "FROM followup_items f "
        "LEFT JOIN messages m ON m.message_id=f.message_id "
        "LEFT JOIN patients p ON p.project_id=f.project_id "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY f.first_seen_at ASC, f.item_id ASC LIMIT ?",
        (*args, batch_limit + 1),
    ).fetchall()
    more_urgent = len(rows) > batch_limit
    page = rows[:batch_limit]
    last_cursor = (
        (float(page[-1]["first_seen_at"]), str(page[-1]["item_id"])) if page else after_cursor
    )
    items = [
        {
            "item_id": r["item_id"],
            "project_id": r["project_id"],
            "message_id": r["message_id"],
            "first_seen_at": r["first_seen_at"],
            "sender_id": r["sender_id"],
            "sender_name": r["sender_name"],
            "patient_name": r["patient_name"],
            "body_preview": "" if r["body_state"] != "full" else (r["body_text"] or "")[:240],
        }
        for r in page
    ]
    return items, more_urgent, last_cursor


def _snapshot_has_first_seen(view):
    # Only a successful schema read distinguishes an older snapshot from a transient failure.
    return any(row[1] == "first_seen" for row in view.db.execute("PRAGMA table_info(messages)"))


def _project_max_cursors(view, allowed, *, has_first_seen):
    """Per-project maximum ``(first_seen, message_id)`` across visible rooms in ``view``."""
    scope_clause = ""
    scope_args = ()
    if allowed is not None:
        allowed_sorted = sorted(pid for pid in allowed if type(pid) is int and pid > 0)
        if not allowed_sorted:
            return {}
        scope_clause = f"WHERE project_id IN ({','.join('?' for _ in allowed_sorted)})"
        scope_args = tuple(allowed_sorted)
    fs_expr = "COALESCE(first_seen, 0.0)" if has_first_seen else "0.0"
    baselines = {}
    for row in view.db.execute(
        f"SELECT project_id, {fs_expr} AS fs, message_id FROM messages {scope_clause}",
        scope_args,
    ):
        pid = int(row["project_id"])
        cand = (float(row["fs"] or 0.0), int(row["message_id"] or 0))
        prev = baselines.get(pid)
        if prev is None or cand > prev:
            baselines[pid] = cand
    # Ensure projects present in patients table with zero messages still get (0.0, 0) baseline
    for row in view.db.execute(f"SELECT project_id FROM patients {scope_clause}", scope_args):
        baselines.setdefault(int(row["project_id"]), (0.0, 0))
    return baselines


_SYNC_LOCK = threading.Lock()
_SYNC_MEMO: dict[tuple[str, str], dict] = {}
_BG_SYNC_NEXT: dict[str, float] = {}
_PRUNE_INTERVAL_S = 86400.0
_SYSTEM_ALERT_INTERVAL_S = 60.0
_BG_SYNC_INTERVAL_S = 20.0


def _batch_pending_messages(view, in_scope_projects, existing_proj_cursors, *, global_last_id, fs_col, batch_limit):
    """Fetch pending MCS messages across all in-scope rooms using chunked batch queries instead of N+1 SQL."""
    untracked = sorted(pid for pid in in_scope_projects if pid not in existing_proj_cursors)
    tracked = sorted(pid for pid in in_scope_projects if pid in existing_proj_cursors)
    pending_rows = []
    new_project_baselines = {}

    if untracked:
        seen_untracked = set()
        # The scan shares one limit across every untracked room in the chunk. Once it is
        # filled, a quiet neighbor can hide behind a busy room's rows, so only a chunk that
        # came back whole may judge its absent rooms empty.
        scan_complete = {}
        for start in range(0, len(untracked), 400):
            chunk = untracked[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            rows = view.db.execute(
                f"SELECT m.message_id, m.project_id, m.sender_id, m.sender_name, m.posted_at_ts, "
                f"{fs_col} AS first_seen, m.body_text, m.body_state, p.patient_name "
                f"FROM messages m LEFT JOIN patients p ON p.project_id=m.project_id "
                f"WHERE m.project_id IN ({marks}) AND m.message_id>? AND COALESCE(m.body_state, '') != 'deleted' "
                f"ORDER BY {fs_col} ASC, m.message_id ASC LIMIT ?",
                (*chunk, global_last_id, batch_limit + 1),
            ).fetchall()
            complete = len(rows) <= batch_limit
            for pid in chunk:
                scan_complete[pid] = complete
            for row in rows:
                seen_untracked.add(int(row["project_id"]))
            pending_rows.extend(rows)
        for pid in seen_untracked:
            new_project_baselines[pid] = (0.0, global_last_id)
        # Rooms hidden behind the limit stay untracked and are scanned again on the next
        # pass; initializing them at their latest message would skip those posts forever.
        empty_untracked = [pid for pid in untracked if pid not in seen_untracked and scan_complete.get(pid)]
        for start in range(0, len(empty_untracked), 400):
            chunk = empty_untracked[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            latest_by_pid = {}
            for row in view.db.execute(
                f"SELECT project_id, fs, message_id FROM ("
                f"  SELECT project_id, {fs_col} AS fs, message_id, "
                f"         ROW_NUMBER() OVER (PARTITION BY project_id ORDER BY {fs_col} DESC, message_id DESC) AS rn "
                f"  FROM messages m WHERE project_id IN ({marks})"
                f") WHERE rn = 1",
                tuple(chunk),
            ):
                latest_by_pid[int(row["project_id"])] = (float(row["fs"] or 0.0), int(row["message_id"] or 0))
            for pid in chunk:
                new_project_baselines[pid] = latest_by_pid.get(pid, (0.0, 0))

    if tracked:
        for start in range(0, len(tracked), 200):
            chunk = tracked[start:start + 200]
            values_sql = ",".join("(?,?,?)" for _ in chunk)
            params = []
            for pid in chunk:
                cur_fs, cur_mid = existing_proj_cursors[pid]
                params.extend((pid, float(cur_fs), int(cur_mid)))
            rows = view.db.execute(
                f"WITH cursors(pid, fs, mid) AS (VALUES {values_sql}) "
                f"SELECT m.message_id, m.project_id, m.sender_id, m.sender_name, m.posted_at_ts, "
                f"{fs_col} AS first_seen, m.body_text, m.body_state, p.patient_name "
                f"FROM cursors c "
                f"JOIN messages m ON m.project_id=c.pid "
                f"LEFT JOIN patients p ON p.project_id=m.project_id "
                f"WHERE COALESCE(m.body_state, '') != 'deleted' "
                f"AND ((c.fs <= 0.0 AND m.message_id > c.mid) "
                f"     OR (c.fs > 0.0 AND ({fs_col} > c.fs OR ({fs_col} = c.fs AND m.message_id > c.mid)))) "
                f"ORDER BY {fs_col} ASC, m.message_id ASC LIMIT ?",
                (*params, batch_limit + 1),
            ).fetchall()
            pending_rows.extend(rows)

    return pending_rows, new_project_baselines


def _maybe_prune_notifications(db, now_wall):
    row = db.execute("SELECT value FROM notification_sync_state WHERE key='last_pruned_at'").fetchone()
    try:
        last_pruned = float(row["value"]) if row is not None else 0.0
    except (TypeError, ValueError):
        last_pruned = 0.0
    if now_wall - last_pruned >= _PRUNE_INTERVAL_S:
        homecare_notifications.prune_notifications(db, now=now_wall)


def _sync_error_log(memo, item, err, now_mono):
    """One JSON line on stderr (the agent's log) when a periodic sync step fails: fixed item and error
    type codes only, never a path, host or patient data. Throttled per item so a persistent failure
    stays visible without flooding the log."""
    key = f"syncerr_{item}"
    if memo is not None:
        if now_mono - memo.get(key, 0.0) < 20.0:
            return
        memo[key] = now_mono
    print(json.dumps({"event": "local_chat_sync_error", "item": item, "error": type(err).__name__}),
          file=sys.stderr, flush=True)


def sync_notifications(db, snapshot, allowed, *, homecare_path=None, server=None):
    """Synchronize overdue task alerts, newly arrived MCS posts, late urgent promotions, system alerts, and pruning.

    Non-blocking across concurrent poll threads, scoped per allowed project set, and uses per-project
    ``(first_seen, message_id)`` plus urgent follow-up cursors so catch-up posts, scope widening, and
    >100 open urgent follow-ups never drop alerts.
    """
    if not _SYNC_LOCK.acquire(blocking=False):
        return
    try:
        scope_tag = _scope_tag(allowed)
        memo_key = (str(Path(homecare_path).resolve()), scope_tag) if homecare_path is not None else None
        memo = _SYNC_MEMO.get(memo_key) if memo_key else None
        now_mono = time.monotonic()
        now_wall = time.time()
        if memo is None or now_mono - memo.get("overdue_at", 0.0) >= 20.0:
            sync_ok = True
            try:
                homecare_notifications.sync_overdue_tasks(db)
            except (OSError, sqlite3.Error, ValueError) as err:
                sync_ok = False
                _sync_error_log(memo, "overdue_tasks", err, now_mono)
            if snapshot is not None:
                import local_chat_notifications
                from mcs_util import config_read_state
                try:
                    local_chat_notifications.renotify_urgent(db, snapshot, config_read_state()[0], allowed=allowed)
                except (OSError, sqlite3.Error, ValueError) as err:
                    sync_ok = False
                    _sync_error_log(memo, "renotify_urgent", err, now_mono)
            try:
                _maybe_prune_notifications(db, now_wall)
            except (OSError, sqlite3.Error, ValueError) as err:
                sync_ok = False
                _sync_error_log(memo, "prune_notifications", err, now_mono)
            if memo_key is not None:
                if len(_SYNC_MEMO) >= 32 and memo is None:
                    _SYNC_MEMO.clear()
                memo = _SYNC_MEMO.setdefault(memo_key, {})
                # A failed step must not look done: leave overdue_at stale so the next poll retries it.
                if sync_ok:
                    memo["overdue_at"] = now_mono

        if server is not None and (memo is None or now_mono - memo.get("sysalert_at", 0.0) >= _SYSTEM_ALERT_INTERVAL_S):
            import local_chat_news
            import local_chat_notifications
            alert_ok = True
            try:
                local_chat_notifications.sync_system_alerts(db, server, now=now_wall)
                local_chat_news.sync(db, server, now=now_wall)
            except (OSError, sqlite3.Error, ValueError) as err:
                alert_ok = False
                _sync_error_log(memo, "system_alerts", err, now_mono)
            if memo_key is not None and alert_ok:
                memo = _SYNC_MEMO.setdefault(memo_key, {})
                memo["sysalert_at"] = now_mono

        if snapshot is None:
            return
        try:
            st = Path(snapshot).stat()
            snap_sig = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            return
        if memo is not None and memo.get("snap_sig") == snap_sig and not memo.get("more_pending"):
            return
        try:
            view = View(snapshot)
        except (OSError, sqlite3.Error, ValueError):
            return
        try:
            generation_id = view.meta.get("generation_id") or ""
            gen_key = "mcs_last_generation" if scope_tag == "all" else f"mcs_last_generation:{scope_tag}"
            last_gen = db.execute("SELECT value FROM notification_sync_state WHERE key=?", (gen_key,)).fetchone()
            last_id_row = db.execute(
                "SELECT value FROM notification_sync_state WHERE key='mcs_last_message_id'").fetchone()
            existing_proj_cursors = homecare_notifications.project_sync_cursors(db)
            has_first_seen = _snapshot_has_first_seen(view)

            # First-ever initialization for this homecare DB: record per-project baselines without historical flood.
            if last_id_row is None and not existing_proj_cursors:
                max_id = view.db.execute("SELECT COALESCE(MAX(message_id), 0) FROM messages").fetchone()[0]
                baselines = _project_max_cursors(view, allowed, has_first_seen=has_first_seen)
                # Advance urgent baseline to latest currently open urgent follow-up without emitting historical alerts.
                init_urgents, _, _ = _open_urgent_followups(view, allowed, after_cursor=None, batch_limit=1000)
                homecare_notifications.sync_mcs_posts(
                    db, [], generation_id=generation_id, max_message_id=int(max_id or 0),
                    urgent_followups=init_urgents, project_baselines=baselines, scope_tag=scope_tag)
                if memo is not None:
                    memo["snap_sig"] = snap_sig
                    memo["more_pending"] = False
                return

            if generation_id and last_gen is not None and last_gen["value"] == generation_id:
                if memo is not None:
                    memo["snap_sig"] = snap_sig
                    memo["more_pending"] = False
                return

            if allowed is not None and not allowed:
                homecare_notifications.sync_mcs_posts(
                    db, [], generation_id=generation_id,
                    max_message_id=int(last_id_row["value"]) if last_id_row else 0,
                    scope_tag=scope_tag)
                if memo is not None:
                    memo["snap_sig"] = snap_sig
                    memo["more_pending"] = False
                return

            # Collect candidate projects in scope
            scope_clause = ""
            scope_args = ()
            if allowed is not None:
                allowed_sorted = sorted(pid for pid in allowed if type(pid) is int and pid > 0)
                scope_clause = f"AND m.project_id IN ({','.join('?' for _ in allowed_sorted)}) "
                scope_args = tuple(allowed_sorted)

            global_last_id = int(last_id_row["value"]) if last_id_row else 0
            # Build per-project cursor predicate so each room advances independently by (first_seen, message_id)
            fs_col = "COALESCE(m.first_seen, 0.0)" if has_first_seen else "0.0"
            in_scope_projects = {
                int(r[0]) for r in view.db.execute(
                    "SELECT project_id FROM patients"
                    + (f" WHERE project_id IN ({','.join('?' for _ in scope_args)})" if scope_args else ""),
                    scope_args,
                )
            } | {
                int(r[0]) for r in view.db.execute(
                    "SELECT DISTINCT m.project_id FROM messages m WHERE 1=1 " + scope_clause,
                    scope_args,
                )
            }

            batch_limit = 100
            pending_rows, new_project_baselines = _batch_pending_messages(
                view, in_scope_projects, existing_proj_cursors,
                global_last_id=global_last_id, fs_col=fs_col, batch_limit=batch_limit,
            )

            pending_rows.sort(key=lambda r: (float(r["first_seen"] or 0.0), int(r["message_id"])))
            more_msgs = len(pending_rows) > batch_limit
            visible = pending_rows[:batch_limit]

            cur_urgent = homecare_notifications.urgent_sync_cursor(db, scope_tag)
            open_urgents, more_urgents, urgent_last_cursor = _open_urgent_followups(
                view, allowed, after_cursor=cur_urgent, batch_limit=100)
            more_pending = more_msgs or more_urgents

            urgent_ids = {u["message_id"] for u in open_urgents}
            if visible:
                msg_ids = [row["message_id"] for row in visible]
                marks = ",".join("?" for _ in msg_ids)
                # A failed read must abort the whole sync through the outer handler: falling back to
                # an empty set would downgrade urgent posts to normal notifications while the cursor
                # still advances past them.
                urgent_ids |= {r[0] for r in view.db.execute(
                    f"SELECT DISTINCT message_id FROM followup_items "
                    f"WHERE kind='urgent' AND closed_at IS NULL AND message_id IN ({marks})",
                    tuple(msg_ids),
                )}
            # Posts of a room's first import predate this install; they move the cursor but alert nobody.
            history_ids = followup_queue.initial_history_ids(view.db, visible)
            events = []
            for row in visible:
                body_missing = row["body_state"] != "full"
                urgent = row["message_id"] in urgent_ids
                events.append({
                    "message_id": row["message_id"],
                    "project_id": row["project_id"],
                    "sender_id": row["sender_id"],
                    "sender_name": row["sender_name"],
                    "patient_name": row["patient_name"],
                    "posted_at_ts": row["posted_at_ts"],
                    "first_seen": float(row["first_seen"] or 0.0),
                    "body_preview": "" if body_missing else (row["body_text"] or "")[:240],
                    "body_missing": body_missing,
                    "urgent": urgent,
                    "quiet": not urgent and row["message_id"] in history_ids,
                })
            max_seen = max([global_last_id, *(row["message_id"] for row in visible)]) if visible else global_last_id
            homecare_notifications.sync_mcs_posts(
                db, events, generation_id=generation_id, max_message_id=max_seen,
                urgent_followups=open_urgents, more_pending=more_pending,
                project_baselines=new_project_baselines or None,
                scope_tag=scope_tag, urgent_cursor_advance=urgent_last_cursor)
            if memo is not None:
                memo["snap_sig"] = snap_sig
                memo["more_pending"] = more_pending
        except (OSError, sqlite3.Error, ValueError):
            return
        finally:
            view.close()
    finally:
        _SYNC_LOCK.release()


def background_sync(server, *, force=False):
    """Run periodic notification, urgent re-alert, system alert, and pruning sync without any browser open.

    ``ChatServer.run_service_pass`` calls it on the service thread, never on the accept loop. Throttled."""
    if server is None or getattr(server, "homecare", None) is None or getattr(server, "read_only", False):
        return False
    key = str(Path(server.homecare).resolve())
    now_mono = time.monotonic()
    if not force and now_mono < _BG_SYNC_NEXT.get(key, 0.0):
        return False
    _BG_SYNC_NEXT[key] = now_mono + _BG_SYNC_INTERVAL_S
    if len(_BG_SYNC_NEXT) > 32:
        _BG_SYNC_NEXT.clear()
        _BG_SYNC_NEXT[key] = now_mono + _BG_SYNC_INTERVAL_S
    try:
        with closing(homecare_store.connect(server.homecare, server.homecare_registry.modules)) as db:
            db.execute("PRAGMA busy_timeout=250")
            sync_notifications(db, server.snapshot, server.allowed, homecare_path=server.homecare, server=server)
            try:
                # Expired or withdrawn visit sound is removed whether recording is switched on or not; a busy
                # ledger or a file that cannot be removed now is retried on the next pass (#1421).
                homecare_audio_retention.purge(db, registry=server.homecare_registry)
                if getattr(server, "transcription", None):
                    server.transcription.tick(db)
            except (OSError, sqlite3.Error, ValueError):
                pass
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        return False
    return True


def mcs_subject(method, route, query, body, result):
    """``(project, patient ids)`` whose MCS room data a home-care answer used, or None.

    Only the routes that resolve MCS rooms are recorded here; pure ledger lists do not
    become MCS reads merely because they sit under api/hc/.
    """
    result = result or {}
    if method == "GET" and route == "patients":
        ids = list(dict.fromkeys(_ids(result.get("items"))))
        return (None, ids) if ids else None
    if method == "GET" and route in ("participation", "professional-candidates", "professional-directory", "professional-roles", "team"):
        ids = [project for project in result.get("projects") or () if _homecare_id(project) is not None]
        return (None, ids) if ids else None
    if method == "GET" and route == "patient-organizations":
        ids = list(dict.fromkeys(_ids(result.get("professionals"))))
        return (None, ids) if ids else None
    if method == "GET" and route in ("patient", "sheet", "patient-workspace",
                                     "sheet-brief", "sheet-timeline", "sheet-post"):
        # A linked room outside the current MCS scope carries no name, but the link itself
        # still tells the reader which MCS room belongs to this patient.
        channel = result.get("mcs") or {}
        ids = _ids([channel], channels=True) + _ids(result.get("candidates"), channels=True)
        ids += _ids(result.get("professionals"))
        if route == "patient":
            ids += _ids(result.get("history"))
            organizations = (result.get("register") or {}).get("patient-organizations") or {}
            ids += _ids((organizations.get("data") or {}).get("professionals"))
        ids = list(dict.fromkeys(ids))
        return ((ids[0] if len(ids) == 1 else None), ids) if ids else None
    if method == "GET" and route == "scope":
        # The resolved MCS rooms of a scope are named in the answer, like a patient list.
        ids = [project for project in result.get("projects") or () if _homecare_id(project) is not None]
        return (None, ids) if ids else None
    if method == "GET" and route == "mcs-context":
        ids = [_homecare_id(project) for project in (result.get("projects") or {})]
        ids = [project for project in ids if project is not None]
        return (None, ids) if ids else None
    if method == "GET" and route == "pharmacy/cooperation/events/unlinked":
        ids = list(dict.fromkeys(_ids(result.get("items"))))
        return (None, ids) if ids else None
    if method == "GET" and route == "linked":
        values = parse_qs(query or "", max_num_fields=5).get("project") or []
        project = _homecare_id(values[0]) if len(values) == 1 else None
        if result.get("project_ids"):
            return (None, _ids([result], channels=True))
        return (project, [project]) if project is not None else None
    if method == "GET" and route == "suggestions":
        ids = list(dict.fromkeys(_ids([item.get("evidence") for item in result.get("items") or ()])))
        return (None, ids) if ids else None
    if method == "GET" and route == "link-candidates":
        listed = [*(result.get("rooms") or ()), *(result.get("waiting") or ()),
                  *((result.get("quiet") or {}).get("rooms") or ())]
        ids = _ids(listed, channels=True)
        for row in result.get("patients") or ():
            ids += _ids(row.get("candidates"), channels=True)
        ids = list(dict.fromkeys(ids))
        return (None, ids) if ids else None
    if method == "POST" and route == "patient.create":
        values = body.get("values") if isinstance(body, dict) else None
        intake = values.get("intake_room") if isinstance(values, dict) else None
        body = intake if isinstance(intake, dict) else None
        route = "link"
    if method == "POST" and route in ("link", "unlink"):
        project = _homecare_id((body or {}).get("project")) if isinstance(body, dict) else None
        return (project, [project]) if project is not None else None
    if method == "POST" and route == "link.bulk":
        # Every row names its own room; a top-level project is not what the write links.
        rows = (body or {}).get("rows") if isinstance(body, dict) else None
        ids = list(dict.fromkeys(_ids(rows if isinstance(rows, list) else ())))
        return (None, ids) if ids else None
    if method == "GET" and route in ("notifications", "messages", "tasks"):
        ids = list(dict.fromkeys(_ids(result.get("items"))))
        return (None, ids) if ids else None
    if method == "GET" and route == "notifications.poll":
        ids = list(dict.fromkeys(_ids(result.get("new_items"))))
        return (None, ids) if ids else None
    if method == "GET" and route == "handover":
        ids = list(dict.fromkeys(
            _ids(result.get("mcs_recent")) + _ids(result.get("messages")) + _ids(result.get("tasks"))))
        return (None, ids) if ids else None
    if method == "GET" and route == "patient-collab":
        ids = list(dict.fromkeys(_ids(result.get("messages")) + _ids(result.get("tasks"))))
        return (None, ids) if ids else None
    if method == "GET" and route in ("message", "task"):
        ids = list(dict.fromkeys(_ids([result.get("record")])))
        return ((ids[0] if len(ids) == 1 else None), ids) if ids else None
    if method == "POST" and route in ("message.create", "task.create"):
        vals = (body or {}).get("values") if isinstance(body, dict) else None
        project = _homecare_id(vals.get("project_id")) if isinstance(vals, dict) else None
        return (project, [project]) if project is not None else None
    return None


_READ_FIELDS = {
    "pharmacy/problem": frozenset({"patient", "id", "version", "plan", "order", "kind", "from", "to", "offset", "history", "actor"}),
    "pharmacy/problem-sources": frozenset({"patient", "id", "version", "link", "kind", "offset", "actor", "source_id", "row_key"}),
    "audio-clip": frozenset({"patient", "visit", "audio", "version", "segment", "offset"}),
    "pharmacy/outstanding-visits": frozenset({"through", "scope", "actor", "staff", "task", "method", "offset"}),
    "visit-move-preview": frozenset({"id", "patient", "staff_id", "visit_date", "start_time", "as_planned",
                                     "planned_minutes", "companions"}),
    "visit-move-slots": frozenset({"id", "day", "days"}),
    "patient-workspace": frozenset({"patient", "project", "part", "scope", "actor"}),
    "sheet": frozenset({"patient", "part", "scope", "actor"}),
    "sheet-brief": frozenset({"patient", "project", "section", "page", "scope", "actor", "compare", "visit"}),
    "sheet-timeline": frozenset({"patient", "project", "cursor", "scope", "actor", "shortcut"}),
    "sheet-post": frozenset({"patient", "project", "message", "part", "page", "cursor", "scope", "actor"}),
    "professional-directory": frozenset({"scope", "actor"}),
    "professional-roles": frozenset({"scope", "actor"}),
    "professional-candidates": frozenset({"patient"}),
    "team": frozenset({"patient", "scope", "actor", "organization", "limit", "offset"}),
    "recipient-schedule": frozenset({"recipient_type", "recipient_id", "month", "preview", "scope", "actor"}),
    "notifications": frozenset({
        "actor", "unread", "snoozed", "bookmarked", "dismissed",
        "category", "severity", "q", "sort", "limit", "before",
    }),
    "notifications.poll": frozenset({"actor", "after_id", "initial", "bg"}),
    "notification-prefs": frozenset({"actor"}),
    "handover": frozenset({"actor", "hours", "overview"}),
    "contact-topics": frozenset({"patient", "recipient_kind", "recipient_id", "offset", "actor", "after",
                                  "thread", "carryover", "selected"}),
    "pharmacy/change-impact": frozenset({"patient", "prescription", "version", "actor", "revision", "offset",
                                         "detail", "id"}),
    "pharmacy/change-reasons": frozenset({"patient", "prescription", "version", "position", "inquiry",
                                          "choices", "actor", "scope"}),
    "pharmacy/change-worklist": frozenset({"date", "scope", "actor", "owner", "offset", "visits"}),
    "pharmacy/my-interventions": frozenset({"actor", "scope", "from", "to", "as_of", "aggregate", "revision"}),
    "pharmacy/hearing-organization": frozenset({"patient", "visit", "version", "scope", "actor"}),
    "pharmacy/hearing-reuse": frozenset({
        "patient", "visit", "id", "operation_id", "impact", "document", "version", "confirmed_version", "actor", "scope",
    }),
    "pharmacy/hearings": frozenset({"patient", "visit", "id", "purpose", "sources", "actor", "scope"}),
    "pharmacy/onsite-checks": frozenset({"patient", "visit", "version", "scope", "actor", "handoff"}),
    "pharmacy/problem-candidates": frozenset({"patient", "problem", "version", "kind", "key", "scope", "actor"}),
    "pharmacy/state-review": frozenset({"patient", "detail", "history", "archive", "scope", "actor"}),
    "pharmacy/wishes": frozenset({"patient", "select", "revision", "id", "offset", "scope", "actor"}),
    "pharmacy/wish-goals": frozenset({"patient", "problem", "revision", "use", "version", "select",
                                      "scope", "actor"}),
    "patient-collab": frozenset({"actor", "patient"}),
    "messages": frozenset({"actor", "channel", "patient", "project", "mentions", "unacked", "unresolved", "bookmarked", "q", "limit", "before"}),
    "message": frozenset({"actor", "id"}),
    "tasks": frozenset({
        "actor", "view", "status", "patient", "project", "bookmarked", "q",
        "limit", "before", "overview", "assignee", "priority", "due_bucket", "sort", "scope",
    }),
    "task": frozenset({"actor", "id"}),
    "audit-log": frozenset({"actor", "tab", "kind", "kind_label", "staff", "range", "from", "to", "limit", "offset", "through"}),
    "staff-security": frozenset({"actor", "staff_id"}),
    "staff-offboarding": frozenset({"actor", "staff_id"}),
    "settings-history": frozenset({"actor", "module", "limit", "offset"}),
    "inference-run": frozenset({"actor", "patient", "run"}),
    "map-status": frozenset({"actor", "before"}),
    "pharmacy/report-status": frozenset({"actor", "scope", "from", "to", "patient_id", "visit_id"}),
    "pharmacy/dispensing.board": frozenset({
        "status", "offset", "step", "due_on", "patient", "prescription", "active", "focus_patient", "focus_prescription",
    }),
    "pharmacy/work-items": frozenset({
        "patient", "id", "on", "episode", "status", "assignee", "before", "offset",
        "through", "scope", "actor", "order", "overdue", "completed_on", "unrecorded",
    }),
    # A usage field's candidates: the search word, the patient, the drug, the rp position, the prescription being corrected.
    "pharmacy/usage-candidates": frozenset({"q", "patient_id", "code_system", "drug_code", "rp_index", "exclude_id", "master", "form"}),
}


def _read_params(route, query):
    """A scoped preview includes the patient filter and acting staff in addition to the selected record."""
    if route == "visit-proposal":
        # Patient sequences and coordinates must not appear in URLs, browser history or referrers.
        raise ValueError("stale_client")
    fields = _READ_FIELDS.get(route)
    limit = len(fields) if fields else 5
    params = parse_qs(query, keep_blank_values=True, max_num_fields=6 if route == "schedule" else limit)
    if route == "schedule":
        if params.get("view") == ["chat-step"]:
            fields = {"date", "view", "patient", "visit", "scope", "actor"}
        elif query and query.count("&") >= limit:
            raise ValueError("bad_arguments")
    if fields and not fields.issuperset(params):
        raise ValueError("bad_arguments")
    return {key: one_param(params, key) for key in list(params)}


@contextmanager
def _team_publication(server, db, route, *, intake=False):
    """Pin the edition actually read by a writer, through its outermost commit."""
    professional = route in {"patient-professional.review", "patient-professional.link", "patient-professional.end"}
    if not intake and not professional and route not in {
            "pharmacy/matching.review", "pharmacy/matching.link", "pharmacy/inquiry.answer",
            "pharmacy/problem.link", "pharmacy/discharge.save"}:
        yield None
        return

    signature = None

    def pin(current):
        nonlocal signature
        importer = getattr(server, "patient_import", None)
        if ((signature is not None and signature != current)
                or (importer is not None and importer.signature != current)):
            raise homecare_store.Conflict("version_conflict")
        signature = current

    with homecare_store.transaction(db):
        if professional or intake:
            pin(_snapshot_signature(server.snapshot, server.allowed))
        # Manual entries remain possible without a snapshot. A referenced post pins it on first read.
        yield pin
        if signature is not None:
            pin(_snapshot_signature(server.snapshot, server.allowed))


def answer(server, method, route, query=None, body=None, *, actor=None, session_member=None, record_access=None,
           session_tag=None, record_rooms=None):
    """The pharmacy records under api/hc/; a fresh connection per request keeps threads apart.

    ``actor`` is the authenticated staff member of a resident-mode read: it replaces whatever the page sent."""
    if server.homecare is None:
        raise ValueError("bad_request")
    registry = server.homecare_registry
    db = homecare_store.connect(server.homecare, registry.modules)
    items = functools.partial(followup_item_ids, server.snapshot, server.allowed)
    # Derived on the server for reads and writes alike; a page can never claim a sign-in.
    resident = bool(getattr(server, "tailnet_host", None) and session_member is not None)
    actor_context = {"staff_id": session_member, "resident": resident, "auth_method": "session" if resident else "none",
                     "session_tag": session_tag if resident else None}
    try:
        if method == "GET":
            params = _read_params(route, query)
            if resident:
                actor = session_member
            if actor is not None:
                params["actor"] = str(actor)
            if route in ("notifications", "notifications.poll", "handover", "tasks"):
                sync_notifications(db, server.snapshot, server.allowed, homecare_path=server.homecare, server=server)
            due_snoozes = None
            if route == "notifications.poll" and params.get("bg") != "1":
                actor_id = _homecare_id(params.get("actor"))
                signed_in = None if getattr(server, "tailnet_host", None) else {"auth_method": "none"}
                # Releasing a snooze writes; a read-only launch without a sign-in leaves it (#452).
                if actor_id is not None and homecare_api.launch_level(db, registry, signed_in) != "read_only":
                    try:
                        due_snoozes = homecare_notifications.release_due_snoozes(
                            db, actor=actor_id, allowed_projects=server.allowed)
                    except (OSError, sqlite3.Error, ValueError):
                        due_snoozes = None
            result = homecare_api.read(db, route, params, registry=registry,
                                     inference_runs=getattr(server, "inference_runs", None),
                                     map_downloads=getattr(server, "map_downloads", None),
                                     sheet_reader=sheet_reader(server.snapshot, server.allowed),
                                     professional_posts=professional_reader(
                                         db, server.snapshot, server.allowed,
                                         record_access=record_access if route in ("sheet", "visits", "schedule", "patient") else None,
                                         record_rooms=record_rooms if route in ("sheet", "visits", "schedule", "patient") else None),
                                     mcs_patients=lambda: mcs_patients(server.snapshot, server.allowed),
                                     identity_candidates=lambda: identity_candidates_for(db, server.snapshot, actor),
                                     followup_items=items,
                                     mcs_activity=lambda project_ids=None: mcs_activity(
                                         server.snapshot, server.allowed, project_ids, homecare_db=db),
                                     allowed=server.allowed,
                                     due_snoozes=due_snoozes, actor_context=actor_context,
                                     care_events=care_event_reader(db, server.snapshot, server.allowed, record_access=record_access))
            return (with_room_facts(db, registry, server.snapshot, server.allowed, result)
                    if route == "link-candidates" else result)
        if resident and route == "patient-professional.review":
            body = {**body, "actor": session_member}
        values = body.get("values") if isinstance(body, dict) else None
        rows = body.get("rows") if isinstance(body, dict) else None
        intake = (route == "patient.create" and isinstance(values, dict) and "intake_room" in values
                  or route == "link.bulk" and isinstance(rows, list) and len(rows) == 1
                  and isinstance(rows[0], dict) and "expected_intake" in rows[0])
        with _team_publication(server, db, route, intake=intake) as pin_publication:
            result = homecare_api.write(
                db, route, body, registry=registry, allowed=server.allowed,
                sheet_reader=sheet_reader(server.snapshot, server.allowed, record_access=record_access),
                professional_posts=professional_reader(db, server.snapshot, server.allowed, record_access=record_access,
                                                       record_rooms=record_rooms if route == "patient-professional.review" else None),
                mcs_patients=lambda: mcs_patients(server.snapshot, server.allowed),
                route_settings=server.route_settings, followup_items=items,
                inference_runs=getattr(server, "inference_runs", None),
                map_downloads=getattr(server, "map_downloads", None),
                actor_context=actor_context,
                room_posts=room_posts_reader(db, server.snapshot, server.allowed, record_access=record_access),
                care_events=care_event_reader(db, server.snapshot, server.allowed, record_access=record_access,
                                              pin_publication=pin_publication))
        if (route in ("link", "link.bulk", "unlink", "patient.update")
                or route == "patient.create" and "linked_project" in result) and hasattr(server, "patient_import"):
            # A pending chart can now be resolved without waiting for another MCS publication.
            server.patient_import.recheck.set()
        return result
    finally:
        db.close()


def session_user(server, raw_cookie, login):
    """The active staff member this session cookie authenticates for this Tailscale login, or None.

    A Tailscale header alone never authenticates: the cookie must be a live server-side session
    whose registered login is this request's login."""
    if not raw_cookie:
        return None
    db = homecare_store.connect(server.homecare, server.homecare_registry.modules)
    try:
        return homecare_sessions.resolve(db, raw_cookie, login)
    finally:
        db.close()


def screen_id(cookie):
    """Non-secret identifier for tab coordination, stable across server restarts."""
    return hashlib.sha256(("ui/" + cookie).encode()).hexdigest()[:32]


def _unlock_value(cookie):
    # A separate, erasable value, useless without the HttpOnly credential. Deleting it immediately
    # locks a shared browser even if a sign-out POST cannot reach the server.
    return screen_id(cookie) + "." + hmac.digest(cookie.encode(), b"mcs/shared/open/v1", "sha256").hex()


def shared_unlock_header(session):
    return f"{UNLOCK_COOKIE}={_unlock_value(session)}; Secure; SameSite=Strict; Path=/"


def direct_session(server, header, peer, *, signing_out=False, describe=False):
    """Resolve approval, local lock and session in one consistent view of the device."""
    cookie = session_cookie(header)
    with closing(homecare_store.connect(server.homecare, server.homecare_registry.modules)) as db:
        if not cookie:
            return homecare_devices.policy(db, peer), None
        with homecare_store.transaction(db):
            policy = homecare_devices.policy(db, peer)
            if policy.shared and not signing_out and not _shared_unlocked(header, cookie):
                return policy, None
            user = homecare_sessions.resolve(db, cookie, peer.login, peer=peer)
            if user and policy.mode == "new":
                policy = homecare_devices.policy(db, peer)
            if describe and user and not policy.shared:
                user["has_passkey"] = db.execute(
                    "SELECT 1 FROM staff_passkeys WHERE staff_id=? AND rp_id=? AND revoked_at IS NULL LIMIT 1",
                    (user["staff_id"], server.tailnet_host)).fetchone() is not None
            return policy, user


def _shared_unlocked(header, cookie):
    unlock = [p.strip().partition("=")[2] for p in header.split(";")
              if p.strip().partition("=")[0] == UNLOCK_COOKIE]
    return len(unlock) == 1 and hmac.compare_digest(unlock[0].encode(), _unlock_value(cookie).encode())


def session_header(session, *, remember=False):
    cookie = f"{SESSION_COOKIE}={session}; HttpOnly; Secure; SameSite=Strict; Path=/"
    return cookie + (f"; Max-Age={homecare_sessions.SESSION_TTL}" if remember else "")


def clear_session_headers():
    """Expire staff session and shared-device unlock cookies on sign-out."""
    return (
        ("Set-Cookie", f"{SESSION_COOKIE}=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0"),
        ("Set-Cookie", f"{LEGACY_SESSION_COOKIE}=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0"),
        ("Set-Cookie", f"{UNLOCK_COOKIE}=; Secure; SameSite=Strict; Path=/; Max-Age=0"),
    )


# Only routes that combine or mutate MCS patient/room linkages need a synchronous import refresh.
_MCS_IMPORT_ROUTES = frozenset({
    "patients", "patient", "sheet", "patient-workspace", "sheet-brief", "sheet-timeline", "sheet-post",
    "linked", "link-candidates", "link", "unlink", "link.bulk",
    "scope", "mcs-context", "participation", "professional-candidates", "professional-directory", "professional-roles",
    "team", "patient-professional.review", "patient-organizations", "suggestions", "pharmacy/cooperation/events/unlinked",
    "patient.create", "patient.update", "output",
})


def browser_csrf(launch_secret, session, user):
    """A page belongs to one key (resident: kept across launches), authenticated browser and staff role."""
    if not session or not user:
        return None
    scope = f"hermes-mcs/reader/v1/{user['staff_id']}/{int(bool(user.get('admin')))}/"
    return hmac.digest(launch_secret.encode(), (scope + session).encode(), "sha256").hex()


def session_cookie(header):
    """The session token of the Cookie header, never logged or echoed."""
    if not header:
        return None
    found = {}
    for part in header.split(";"):
        name, _, value = part.strip().partition("=")
        if value:
            found.setdefault(name, value)
    return found.get(SESSION_COOKIE) or found.get(LEGACY_SESSION_COOKIE)


def enroll(handler, body):
    """Redeem a single-use enrollment token and set the staff session cookie."""
    if not isinstance(body, dict) or not isinstance(body.get("token"), str):
        handler._error(400, "bad_request")
        return
    server = handler.server
    db = None
    try:
        db = homecare_store.connect(server.homecare, server.homecare_registry.modules)
        try:
            session, staff = homecare_sessions.redeem(
                db, body["token"], handler.login, registry=server.homecare_registry, name=body.get("name"),
                peer=getattr(handler, "verified_peer", None))
        except ValueError as exc:
            handler._denied(handler.login, "enrollment_failed")
            handler._error(403, str(exc))
            return
    except (OSError, sqlite3.Error):
        handler._error(503, "storage_unavailable")
        return
    finally:
        if db is not None:
            db.close()
    keep = bool(getattr(handler, "verified_peer", None)) and body.get("remember") is True
    cookie = session_header(session, remember=keep)
    # Every answer that sets cookies carries no-store and the same page policy.
    payload = json.dumps({"ok": True, "user": {"staff_id": staff["staff_id"], "name": staff["name"]}},
                         ensure_ascii=False).encode()
    handler._send(200, payload, "application/json", (("Set-Cookie", cookie),))


def _record(handler, method, route, subject, outcome, query=None):
    """Whether the MCS rooms of ``subject`` were recorded (always true outside resident mode)."""
    if subject is None or not handler.server.tailnet_host:
        return True
    project, patients = subject
    # The access log keeps only [a-z0-9_.] kinds, so a route like pharmacy/cooperation/events/unlinked
    # or mcs-context is spelled with dots and underscores instead of turning into "invalid".
    kind = "homecare." + route.replace("/", ".").replace("-", "_")
    return handler._audit("view" if method == "GET" else "command", kind, outcome=outcome,
                          **local_chat_access.fields(kind, query, project, patients))


def _failed(handler, method, route, subject, outcome):
    """Close a recorded submission whose write did not happen, like request.confirm's enqueue_failed."""
    if subject is not None:
        _record(handler, method, route, subject, outcome)


def _link_subject(server, subject):
    """The server's stored membership, never IDs asserted by the page, expands a submission."""
    if subject is None or not server.tailnet_host:
        return subject
    selected, requested = subject
    ids = []
    with closing(homecare_store.connect_readonly(server.homecare)) as db:
        for project in requested:
            if server.allowed is not None and project not in server.allowed:
                ids.append(project)
                continue
            ids.extend(pid for pid in homecare_links.channel_projects(db, project)
                       if server.allowed is None or pid in server.allowed)
    ids = list(dict.fromkeys(ids))
    return (selected if len(ids) == 1 else None, ids)


def handle(handler, method, route, query=None, body=None):
    """Answer one api/hc/ request; answers that used MCS rooms are recorded before they are returned."""
    allowed = handler.server.allowed
    subject = None
    try:
        if route in _MCS_IMPORT_ROUTES:
            refresh_import(handler.server)
        if method == "POST" and route in ("link", "unlink", "link.bulk", "patient.create"):
            # Record both source rooms before any mutation. An unavailable log blocks the write.
            subject = _link_subject(handler.server, mcs_subject(method, route, query, body, None))
            if subject is not None:
                outcome = ("project_not_allowed" if allowed is not None
                           and any(project not in allowed for project in subject[1]) else "submit")
                if not _record(handler, method, route, subject, outcome):
                    handler._error(503, "access_log_unavailable")
                    return
        pre_recorded = subject is not None
        # Who reads is the authenticated staff member, never what the page says (POST bodies are set by the caller).
        # The session member is derived for writes too: settings and security-sensitive operations need the
        # server-side actor context, which a body can never spoof.
        session_member = handler.user["staff_id"] if handler.server.tailnet_host and handler.user else None
        reader = session_member if method == "GET" else None
        session_tag = (homecare_sessions.recording_tag(session_cookie(handler._cookie_header()))
                       if session_member is not None else None)

        def record_access(project):
            return _record(handler, "GET", route, (project, [project]), "ok" if method == "GET" else "submit")

        reviewed = set()

        def record_rooms(projects):
            if method == "GET":
                reviewed.update(projects)
                return True
            return _record(handler, "GET", route, (projects[0] if len(projects) == 1 else None, projects), "submit")

        result = answer(handler.server, method, route, query, body, actor=reader, session_member=session_member,
                        record_access=record_access, session_tag=session_tag, record_rooms=record_rooms)
        if method == "GET" and route == "staff-security" and isinstance(result.get("sessions"), list):
            # The list names which login is this very screen, so ending it can say so first.
            with closing(homecare_store.connect_readonly(handler.server.homecare)) as db:
                homecare_sessions.mark_current(db, result["sessions"], session_cookie(handler._cookie_header()))
    except AccessLogError:
        handler._error(503, "access_log_unavailable")
    except homecare_store.Conflict as exc:
        _failed(handler, method, route, subject, "conflict")
        handler._json(409, homecare_api.error_body(exc))
    except ValueError as exc:
        _failed(handler, method, route, subject, "rejected")
        if route in ("file", "file.withdraw") and str(exc) == "project_not_allowed":
            # The browser must not be able to distinguish hidden files from absent ones.
            exc = ValueError("not_found")
        handler._json(400, homecare_api.error_body(exc))
    except OverflowError:
        # An id beyond SQLite's integer range names no record.
        _failed(handler, method, route, subject, "rejected")
        handler._error(400, "bad_request")
    except (OSError, sqlite3.Error):
        _failed(handler, method, route, subject, "storage_unavailable")
        handler._error(503, "storage_unavailable")
    else:
        shown = mcs_subject(method, route, query, body, result)
        if reviewed:
            reviewed.update(shown[1] if shown else ())
            shown = (next(iter(reviewed)) if len(reviewed) == 1 else None, sorted(reviewed))
        if pre_recorded or _record(handler, method, route, shown, "ok", query):
            if isinstance(result, homecare_outputs.OutputPayload):
                handler._send(200, result.data, result.mime, result.headers)
            elif method == "GET" and route == "team":
                handler._json(200, {key: value for key, value in result.items() if key != "projects"})
            elif method == "GET" and route in ("professional-directory", "professional-roles"):
                data = {"items": result["items"], "identity_uncertain": result["identity_uncertain"]}
                if route == "professional-roles":
                    data.update(rooms=result["rooms"], latest_date=result["latest_date"],
                                valid_for_seconds=result["valid_for_seconds"])
                handler._json(200, data)
            elif method == "GET" and route == "notifications.poll" and not result.get("new_items"):
                raw_tag = json.dumps([
                    result.get("latest_id"), result.get("has_more_new"), result.get("dismissal_revision"),
                    result.get("unread_total"), result.get("unread_urgent"),
                    result.get("snoozed_total"), result.get("bookmarked_total"),
                    sorted((result.get("unread_by_category") or {}).items()),
                    result.get("on_duty"), result.get("quiet_active"), result.get("browser_notify"),
                ], separators=(",", ":")).encode()
                etag = '"hcnp-' + hashlib.sha256(raw_tag).hexdigest()[:24] + '"'
                inm = handler.headers.get("If-None-Match") or ""
                if any(part.strip() in ("*", etag, "W/" + etag) for part in inm.split(",")):
                    handler._send(304, b"", "text/plain; charset=utf-8", (("ETag", etag),))
                else:
                    handler._json(200, result, headers=(("ETag", etag),))
            elif method == "POST" and route == "session.signout":
                handler._json(200, result, headers=clear_session_headers())
            else:
                handler._json(200, result)
        else:
            handler._error(503, "access_log_unavailable")
