"""投稿の一覧に出す画像の縮小表示の提示と許可: どの読取りが返した画像を、誰に、いつまで配ってよいかを決める。

通常起動ではこのMacの画面へそのまま提示する。常駐モードでは、読取りごとに1件記録してから、その読取りが返した画像に限って
短時間だけ許可する。配信そのもの（api/mcs-attachment-preview）は local_chat_files が行う。"""
import re
import secrets
import threading
import time
from urllib.parse import parse_qs

import local_chat_access

# An inline preview is the stored image scaled by the browser, so only images small enough to scale are offered.
MAX_PREVIEW_BYTES = 8 * 1024 * 1024
PREVIEW_NAME = re.compile(r"\.(?:jpe?g|png|gif|webp)\Z", re.IGNORECASE)
# The MCS reads whose answer is a page of posts, or one post's attachment list.
PREVIEW_ROUTES = frozenset({"timeline", "thread", "search", "senders", "chats", "attachments"})
PREVIEW_GRANT_SECONDS = 30 * 60
PREVIEW_GRANTS = 512


class PreviewGrants:
    """Which images one recorded list read may show inline, and to whom: each grant names the staff member and
    the attachments that read returned, and ends on its own after ``PREVIEW_GRANT_SECONDS``."""

    def __init__(self, clock=time.monotonic):
        self._lock, self._grants, self._clock = threading.Lock(), {}, clock

    def issue(self, actor, attachment_ids):
        token, now = secrets.token_urlsafe(24), self._clock()
        with self._lock:
            self._grants = {key: grant for key, grant in self._grants.items() if grant[2] > now}
            while len(self._grants) >= PREVIEW_GRANTS:
                del self._grants[next(iter(self._grants))]
            self._grants[token] = (actor, frozenset(attachment_ids), now + PREVIEW_GRANT_SECONDS)
        return token

    def allows(self, token, actor, attachment_id):
        with self._lock:
            grant = self._grants.get(token)
        return bool(grant and grant[0] == actor and attachment_id in grant[1] and grant[2] > self._clock())


def preview_actor(handler):
    """The staff member a grant is issued to and checked against."""
    return handler.user["staff_id"], getattr(handler, "login", None)


def _named_room(query):
    """The room a request names, or None: plain ASCII digits only, as the read itself requires."""
    asked = parse_qs(query or "", max_num_fields=10).get("project", [])
    return int(asked[0]) if len(asked) == 1 and asked[0].isascii() and asked[0].isdigit() else None


def _page_files(kind, query, page):
    """(attachment row, its room) for every attachment a page of posts, or one post's attachment list, carries."""
    if kind == "attachments":
        room = _named_room(query)
        for file in () if room is None else page.get("items") or ():
            yield file, room
        return
    for key in ("items", "replies"):
        for post in page.get(key) or ():
            for file in post.get("attachment_files") or ():
                yield file, post.get("project_id")


def _offer(handler, listed, record):
    """Mark the stored images among ``listed`` that the screen may show inline. ``record(rooms)`` gives the
    access-record fields of the read that returned them, so the list is recorded the way that read was."""
    server = handler.server
    resident = bool(server.tailnet_host)
    if resident and (handler.user is None or getattr(server, "read_only", False)):
        return
    files = [(file, project) for file, project in listed
             if file.get("state") == "downloaded" and type(file.get("bytes")) is int
             and 0 < file["bytes"] <= MAX_PREVIEW_BYTES and PREVIEW_NAME.search(file.get("name") or "")
             and type(file.get("attachment_id")) is int and type(project) is int]
    if not files:
        return
    grant = ""
    if resident:
        grants = getattr(server, "preview_grants", None)
        rooms = sorted({project for _file, project in files})
        if grants is None or not handler._audit("view", "mcs_attachment_list", outcome="ok", **record(rooms)):
            return
        grant = "&grant=" + grants.issue(preview_actor(handler), [file["attachment_id"] for file, _project in files])
    for file, project in files:
        file["preview"] = f"api/mcs-attachment-preview?id={file['attachment_id']}&project={project}{grant}"


def offer_previews(handler, route, query, result):
    """Mark the stored images of an answered MCS read that its screen may show inline, scaled down.

    A normal launch offers them to its own loopback page. A resident server records the page once as
    ``mcs_attachment_list`` and grants exactly these images to this staff member for a short time; a page
    that cannot be recorded offers none. The record follows the page's own read: it names the room only
    when the request does, so a screen of many patients keeps its range and count however many of them
    have an image, and it says whether the page was searched. Opening an original stays with
    ``api/mcs-attachment``."""
    if route in PREVIEW_ROUTES:
        searched = bool(parse_qs(query or "", max_num_fields=10).get("q"))
        _offer(handler, _page_files(route, query, result), lambda rooms: {
            "query": searched, **local_chat_access.fields(route, query, _named_room(query), rooms)})


def offer_sheet_previews(handler, route, query, result):
    """The same for the MCS posts of one patient's chart (``hc/sheet-timeline``, ``hc/sheet-post``), whose
    answer wraps the page. The chart is one patient's, so its record names the rooms."""
    if route == "sheet-timeline":
        kind, page = "timeline", result.get("timeline")
    elif route == "sheet-post":
        kind, page = parse_qs(query or "", max_num_fields=10).get("part", [""])[0], result.get("data")
    else:
        return
    if kind in ("timeline", "thread", "attachments") and isinstance(page, dict):
        _offer(handler, _page_files(kind, query, page),
               lambda rooms: {"project_id": rooms[0] if len(rooms) == 1 else None, "patients": rooms})
