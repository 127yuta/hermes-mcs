"""Reuse short, source-checked background and measurement displays for incremental care-board searches."""
from __future__ import annotations

import sys
import time
from typing import NamedTuple

import generation_store
import local_chat_view
from mcs_queries import EXTRACTION_KINDS_SQL
import notify_views
import patient_context_refresh_state as context_state
import patient_context_view
import scope_temp

# Search terms, permissions, candidates and scores never enter the store. Each key holds one
# small immutable card list. The shared store drops old generations. Large rooms are still
# searched in full within the read deadline; they just do not displace the smaller ones.
_STORE = "care_search_records"
_MAX_LISTS = 512
_MAX_BYTES = 16 * 1024
SOURCES = ("background", "measurements")


class _Record(NamedTuple):
    title: str
    text: str
    at: float | str | None
    message: int | None = None
    subject: str | None = None
    historical: bool = False


def _background(view, pid, cfg, check):
    data = patient_context_view.evidence(view.db, pid, cfg=cfg)
    if data["project_id"] != pid:
        return (), "unavailable"
    partial = notify_views.analysis_incomplete(data) or data.get("unanalysed_posts")
    rows = []
    for sentence in data.get("summary") or ():
        if isinstance(sentence, dict) and isinstance(sentence.get("text"), str):
            rows.append(_Record("背景のまとめ", sentence["text"], data.get("as_of")))
    for item in data["items"]:
        check()
        category = item["category"]
        title = local_chat_view.SECTION_LABELS.get(category, ("背景の記録",))[0]
        # Keep the patient's card boundaries on multiline evidence and attribution.
        shown = local_chat_view._context_item(item, category)
        text = shown.get("evidence") or shown.get("text")
        mid = item.get("parent_message_id") if item.get("source") == "attachment_ocr" else shown["message_id"]
        if isinstance(text, str) and text:
            rows.append(_Record(title, text, shown["posted_at_ts"], mid, shown.get("subject") or "unspecified"))
    return tuple(rows), "incomplete" if partial else None


def _measurements(view, pid, cfg, check):
    page = local_chat_view.verified_measurements(view, pid, cfg, checkpoint=check)
    if not page or "reason" in page and page["reason"] != "observations_unavailable":
        return (), "incomplete"
    rows = []
    for row in page["items"]:
        check()
        day = row.get("measured_on")
        title = notify_views.measurement_name(row)
        text = " ".join(str(v) for v in (row["value"], row.get("unit"), row.get("condition"), day) if v is not None)
        if not row["message_id"]:
            return (), "incomplete"
        rows.append(_Record(title, text, day or row.get("posted_at"), row["message_id"],
                            historical=row["state"] == "history"))
    return tuple(rows), None


def _small(rows):
    size = sys.getsizeof(rows)
    for row in rows:
        size += sys.getsizeof(row)
        for value in row:
            if type(value) not in (str, int, float, bool, type(None)):
                return False
            size += sys.getsizeof(value)
        if size > _MAX_BYTES:
            return False
    return True


def _read(view, pid, source, cfg, generation, check):
    now = time.monotonic()
    if generation:
        key = (_STORE, pid, source, *generation[1:])
        cached = generation_store.get(generation[0], key)
        if cached and now < cached[0]:
            return cached[1]
    read = _background if source == "background" else _measurements
    result = read(view, pid, cfg, check)
    check()
    rows, issue = result
    if generation and (rows or not issue) and _small(rows):
        generation_store.set_bounded(generation[0], key, (now + patient_context_view.EVIDENCE_REUSE_S, result),
                                     group=_STORE, limit=_MAX_LISTS)
    return result


def _eligible(db, rooms):
    # The join also finds earlier extraction formats that carried a message_id but no project_id.
    scope = scope_temp.project_filter(db, rooms, "p.project_id")
    return db.execute(
        "SELECT p.project_id, EXISTS(SELECT 1 FROM messages m JOIN artifacts a USING(message_id) "
        f"WHERE m.project_id=p.project_id AND a.kind IN ({EXTRACTION_KINDS_SQL})), "
        "EXISTS(SELECT 1 FROM artifacts a WHERE a.project_id=p.project_id AND a.kind IN (?,?)), "
        "EXISTS(SELECT 1 FROM messages m WHERE m.project_id=p.project_id AND m.body_state IS NOT 'deleted') "
        "FROM patients p WHERE 1" + scope + " ORDER BY p.project_id", (context_state.KIND, context_state.LEGACY_KIND))


def search(view, rooms, results, check, visible_post):
    """Only the caller's authorized rooms. Recheck access to every cited post even on a cache hit."""
    wanted = [source for source in SOURCES if results.wants(source)]
    if not wanted:
        return
    results.include(*wanted)
    check()
    cfg = local_chat_view._settings()[0]
    if cfg is None:
        for source in wanted:
            results.problem(source, "unavailable")
        return
    generation = patient_context_view.projection_generation(view.db, cfg)
    for pid, extracted, overview, posts in _eligible(view.db, rooms):
        for source in wanted:
            check()
            if not extracted and not (source == "background" and overview):
                if posts:
                    results.problem(source, "incomplete")
                continue
            records, problem = _read(view, pid, source, cfg, generation, check)
            if problem:
                results.problem(source, problem)
            for row in records:
                check()
                match = results.query.match(row.title, row.text, names=(rooms[pid],))
                # A name alone must not list every finding on a chart.
                if not match or match[1] == "name":
                    continue
                mid = row.message
                if mid is not None and (type(mid) is not int or not 0 < mid < 2**63 or not visible_post(pid, mid)):
                    results.problem(source, "incomplete")
                    continue
                results.keep(source, match, title=row.title, text=row.text, at=row.at, patient_name=rooms[pid],
                             project_id=pid, message_id=mid or None, subject=row.subject, historical=row.historical)
