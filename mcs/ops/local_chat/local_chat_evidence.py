"""Search one authorized patient's evidence without retaining terms, originals or a result cache."""
import base64
from contextlib import contextmanager
import hmac
import json
import secrets
import sqlite3
import time

import care_search
import homecare_evidence
import homecare_links
import homecare_records
import homecare_scope
import homecare_search
import homecare_store
import local_chat_homecare as hc
import local_chat_module_http
import local_chat_view
import search_text_index
import sql_deadline

_CHANGED = "cursor_scope_or_generation_changed"
# An in-flight continuation cannot survive a server restart. Nothing is written to disk.
_KEY = secrets.token_bytes(32)


def _tag(parts):
    return hmac.digest(_KEY, json.dumps(parts, separators=(",", ":")).encode(), "sha256").hex()


def _token(context, position, *, detail=False):
    key = base64.urlsafe_b64encode(json.dumps(position).encode()).decode()
    return key + "." + _tag((context, key, detail))


def _position(context, params):
    detail = "detail" in params
    if "cursor" not in params and not detail:
        return (), False
    token = params["detail" if detail else "cursor"]
    if ("cursor" in params and detail) or not token.isascii() or len(token) > 256:
        raise ValueError("search_cursor_invalid")
    key, _, mac = token.partition(".")
    if not hmac.compare_digest(_tag((context, key, detail)), mac):
        raise ValueError(_CHANGED)
    return tuple(json.loads(base64.urlsafe_b64decode(key))), detail


@contextmanager
def _bounded(db, seconds):
    deadline = time.monotonic() + seconds
    sql_deadline.stop_at(db, deadline)
    try:
        yield deadline
    finally:
        sql_deadline.release(db)


def _page(rows, results, context, detail, deadline):
    items, last = [], ()
    for key, meta, fields in rows:
        if time.monotonic() >= deadline:
            raise sqlite3.OperationalError("interrupted")
        # Whitespace separates AND terms. A term may not straddle two unrelated field values.
        terms = results.query.terms
        keys = [care_search.body_key(value) for _, value in fields]
        if not all(any(term in value for value in keys) for term in terms):
            continue
        if len(items) == results.limit:
            return {"items": items, "next_cursor": _token(context, last)}
        index = next(i for i, value in enumerate(keys) if any(term in value for term in terms))
        label, text = fields[index]
        item = {"at": key[0], "id": key[1], "line": key[2], **meta, "field": label,
                **results.query.snippet(text), "detail": _token(context, key, detail=True)}
        if detail:
            item["original"] = [{"label": name, "text": value} for name, value in fields]
        items.append(item)
        last = key
    if detail and not items:
        raise ValueError(_CHANGED)
    return {"items": items, "next_cursor": None}


def _posts(view, rooms, start, end, position, detail, candidates):
    marks, args = homecare_store.in_values(rooms)
    clause = ""
    args = (*args, start, end)
    if position:
        clause += " AND (m.posted_at_ts,m.message_id,0) " + ("=" if detail else "<") + " (?,?,?)"
        args += position
    if candidates is not None:
        clause += " AND m.message_id IN (SELECT value FROM json_each(?))"
        args += (json.dumps(candidates),)
    sql = f"""
        SELECT m.project_id,m.message_id,m.posted_at_ts,m.updated_seen,m.content_hash,m.body_text
        FROM messages m WHERE m.project_id IN ({marks}) AND m.posted_at_ts>=? AND m.posted_at_ts<?
        AND {search_text_index.SEARCHABLE_POST_SQL} AND m.content_hash IS NOT NULL {clause}
        ORDER BY m.posted_at_ts DESC,m.message_id DESC"""
    for row in view.db.execute(sql, args):
        # No joined parent, attachment, summary or automatically quoted reply context.
        yield (row["posted_at_ts"], row["message_id"], 0), {
            "version": row["content_hash"], "project_id": row["project_id"], "recorded_at": row["updated_seen"]
        }, [("投稿", row["body_text"])]


def _chat(view, rooms, *, cfg, results, params, context, window):
    context = _tag((context, rooms, view.meta["generation_id"]))
    position, detail = _position(context, params)
    start, end = homecare_evidence.timestamps(*window)
    with _bounded(view.db, local_chat_view.SEARCH_ALL_SECONDS) as deadline:
        candidates = None if detail else search_text_index.candidate_ids(view.db, results.query.terms)
        rows = _posts(view, rooms, start, end, position, detail, candidates)
        page = _page(rows, results, context, detail, deadline)
        # A missing index falls back to the published originals. A missing body cannot.
        marks, args = homecare_store.in_values(rooms)
        covered = view.db.execute(
            f"SELECT count(*) FROM patients WHERE project_id IN ({marks}) AND fetch_state='complete' "
            "AND (history_floor=-1 OR history_floor BETWEEN 1 AND ?)", (*args, start)).fetchone()[0]
        gap = view.db.execute(
            f"SELECT 1 FROM messages WHERE project_id IN ({marks}) AND body_state IS NOT 'deleted' AND "
            f"(posted_at_ts IS NULL OR (posted_at_ts>=? AND posted_at_ts<? AND ({search_text_index.UNAVAILABLE_BODY_SQL} "
            "OR content_hash IS NULL))) LIMIT 1", (*args, start, end)).fetchone()
        return {**page, "snapshot": view.meta, "state": "partial" if gap or covered != len(rooms) else "ok",
                "indexed": candidates is not None}


def _revision(db, patient, scope, actor, allowed):
    homecare_links.require_patient_scope(db, patient, allowed)
    if actor is not None:
        homecare_records.require_actor(db, actor)
    visible = homecare_scope.visit_filter(db, scope, actor=actor)
    if visible is not None and patient not in visible:
        raise ValueError("bad_scope")
    row = db.execute("SELECT version FROM patients WHERE patient_id=?", (patient,)).fetchone()
    if row is None:
        raise ValueError("project_not_allowed")
    return _tag((patient, row[0], scope, actor, None if allowed is None else sorted(allowed),
                 homecare_scope.ledger_version(db), homecare_links.history_heads(db, patient_id=patient)))


def search(server, results, params, *, actor, scope, projects, patients):
    """Each source is a separate request; a failed publication never blocks a ledger read."""
    sources = local_chat_module_http.evidence(server.homecare_registry)
    patient = homecare_records.record_id(params.get("patient"))
    if patients is not None and patient not in patients:
        raise ValueError("bad_scope")
    source = params.get("source")
    provider_params = params.pop("provider_params", {})
    # Check the public search scope and the source's own filters before opening a ledger or a continuation.
    if source != "chat" and source not in sources:
        raise ValueError("bad_search_filter")
    if source == "chat":
        if provider_params:
            raise ValueError("bad_search_filter")
        filters = {}
    else:
        declared = sources[source]
        if set(provider_params) - set(declared.params):
            raise ValueError("bad_search_filter")
        filters = {key: provider_params[key] for key in declared.params if key in provider_params}
    window = homecare_evidence.window(params)
    with hc.directory_snapshot(server.homecare) as db:
        revision = _revision(db, patient, scope, actor, server.allowed)
        context = _tag((revision, source, window, results.query.terms, sorted(filters.items())))
        if source == "chat":
            allowed = homecare_links.compose_scope(server.allowed, projects)
            reader = hc.care_event_reader(db, server.snapshot, allowed)
            try:
                page = (reader.patient_read(patient, _chat, with_config=False, results=results, params=params,
                                            context=context, window=window)
                        if server.snapshot is not None else None)
            except homecare_store.Conflict as exc:
                raise ValueError(_CHANGED) from exc
            if page is None:
                if "detail" in params or "cursor" in params:
                    raise ValueError(_CHANGED)
                page = {"items": [], "state": "missing"}
        else:
            position, detail = _position(context, params)
            with _bounded(db, homecare_search.LEDGER_SECONDS) as deadline:
                rows = sources[source].rows(db, patient, source, *window, position, detail=detail, **filters)
                page = {**_page(rows, results, context, detail, deadline), "state": "ok"}
    # Check the authority on a fresh connection before returning an excerpt or an original.
    with hc.directory_snapshot(server.homecare) as db:
        if revision != _revision(db, patient, scope, actor, server.allowed):
            raise ValueError(_CHANGED)
    return {"patient_id": patient, "source": source, "revision": revision, **page}
