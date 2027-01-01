"""画面と訪問準備で使う公開済みの部屋、訪問前の資料、介護記録の読取り。"""
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from access_log import AccessLogError
import homecare_links
import homecare_store
from homecare_visits import SITE_TIME
import local_chat_view
from mcs_view import View
import patient_channels
from self_identity import is_own_station_message


def snapshot_signature(snapshot, allowed):
    resolved = Path(snapshot).resolve()
    st = resolved.stat()
    scope_key = None if allowed is None else tuple(sorted(allowed))
    return (str(resolved), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size, scope_key)


def related_rooms(view, allowed, projects):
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

            yield related_rooms(view, allowed, projects), render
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

        signature = snapshot_signature(snapshot, allowed)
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
        if signature != snapshot_signature(snapshot, allowed):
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
