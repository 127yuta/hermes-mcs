"""The grouped form of GET api/search-all, with a private query header and the current reader's scope."""
from contextlib import ExitStack, closing
import re
import sqlite3
from urllib.parse import parse_qs, unquote

import care_search
import care_search_records
import care_search_view
import homecare_search
import local_chat_homecare as hc
import local_chat_view
from mcs_view import View

HEADER = "X-MCS-Search"
SNAPSHOT = frozenset({"chat", "attachment_ocr", "rooms", "summaries", "registered", "followups", "requests",
                      "attachments", "drugs", "signals", "handoffs", *care_search_records.SOURCES})


def _request(query, headers, user, *, resident):
    params = parse_qs(query, keep_blank_values=True, max_num_fields=10)
    group = hc.one_param(params, "group")
    evidence = None
    if group == "patient_evidence":
        evidence = {key: hc.one_param(params, key) for key in ("patient", "source", "from", "to", "cursor", "detail")
                    if key in params}
    order = hc.one_param(params, "order", "relevance")
    limit = hc.one_param(params, "limit", str(care_search.GROUP_LIMIT))
    actor = hc.one_param(params, "actor")
    scope = hc.one_param(params, "scope", "all")
    if (params or not group or not re.fullmatch(r"[a-z_]{1,32}", group) or order not in ("relevance", "latest")
            or not re.fullmatch(r"[1-9][0-9]{0,2}", limit) or not scope):
        raise ValueError("bad_arguments")
    if actor is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,18}", actor) or int(actor) >= 2**63:
            raise ValueError("bad_arguments")
        actor = int(actor)
    if resident:
        if not user or not user.get("staff_id") or (actor is not None and actor != user["staff_id"]):
            raise ValueError("actor_required")
        actor = user["staff_id"]
    # A UTF-8 code point takes up to twelve ASCII bytes in encodeURIComponent. Neither the
    # URL nor an access record should ever contain these search terms.
    if (len(headers) != 1 or len(headers[0]) > 12 * care_search.QUERY_LIMIT or not headers[0].isascii()
            or re.search(r"%(?![0-9A-Fa-f]{2})", headers[0])):
        raise ValueError("bad_query")
    text = unquote(headers[0], errors="strict")
    return care_search.Results(text, group=group, limit=int(limit), newest=order == "latest"), scope, actor, evidence


def grouped(server, query, headers, *, user, projects, patients):
    """Resolve authority before dispatch. A read-only launch never opens the home-care database."""
    resident = bool(server.tailnet_host)
    results, scope, actor, evidence = _request(query, headers, user, resident=resident)
    read_only = getattr(server, "read_only", False)
    ledger = None if read_only else server.homecare
    if scope != "all" and (ledger is None or projects is None or patients is None):
        raise ValueError("bad_scope")
    if scope == "mine" and (not resident or actor is None):
        raise ValueError("bad_scope")
    if evidence is not None:
        if ledger is None:
            raise ValueError("project_not_allowed")
        import local_chat_evidence
        return local_chat_evidence.search(server, results, evidence, actor=actor, scope=scope,
                                          projects=projects, patients=patients)
    missing = []
    meta = {}
    read_snapshot = results.group == "all" or results.group in SNAPSHOT
    with ExitStack() as stack:
        snapshot = None
        if (read_snapshot or results.group == "notifications") and server.snapshot is not None:
            try:
                view = stack.enter_context(closing(View(server.snapshot)))
                snapshot = care_search_view.SnapshotSearch(view, projects, results, resident=resident and not read_only)
                meta["snapshot"] = view.meta
            except ValueError as exc:
                if str(exc) not in ("snapshot_upgrade_required", "published_snapshot_required"):
                    raise
            except (OSError, sqlite3.Error):
                pass
        if snapshot is None and read_snapshot:
            missing.append("snapshot")

        def mcs_patients():
            # Reuse the same publication for a mixed search. A contacts-only search opens it lazily.
            if snapshot is not None:
                return local_chat_view.patient_names(snapshot.view, projects)
            if not read_snapshot:
                return hc.mcs_patients(server.snapshot, projects)
            return None

        if ledger is not None and results.group not in SNAPSHOT:
            try:
                with hc.directory_snapshot(ledger) as db:
                    homecare_search.LedgerSearch(
                        db, results, registry=server.homecare_registry, allowed=server.allowed, patients=patients,
                        projects=projects, actor=actor, resident=resident,
                        visible_posts=snapshot.visible_posts if snapshot else None, mcs_patients=mcs_patients).run()
            except (OSError, sqlite3.Error):
                missing.append("ledger")
            if actor is None and results.group == "all":
                meta["operator_required"] = True
        if snapshot and read_snapshot:
            try:
                meta["coverage"] = snapshot.run()
            except (OSError, sqlite3.Error):
                missing.append("snapshot")
    data = results.response()
    if results.group != "all" and not data["groups"] and not missing:
        raise ValueError("bad_arguments")
    return {**meta, **data, "missing": missing}
