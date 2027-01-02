"""Project MCS source rooms into one patient list entry before filtering or paging."""
from patient_channels import ROOM_TYPES
from patient_name_search import matches_identity, patient_name_key
import scope_temp


def matching_projects(rooms, pairs, query, *, partial_id=False):
    """Search both names and numbers of each authorized channel before loading its statistics."""
    terms = [patient_name_key(word) for word in query.split()]
    names = {row["project_id"]: row["patient_name"] for row in rooms}
    selected = []
    for project in names:
        ids = pairs.get(project, (project,))
        if project == ids[0] and matches_identity(terms, (names[pid] for pid in ids), ids, partial_id=partial_id):
            selected.extend(ids)
    return sorted(selected)


def paired_list(db, sql, pairs):
    """Join only the pre-authorized room pairs. Keep incomplete coverage and unknown counts visible."""
    table = scope_temp.channel_table(db, pairs)
    sql = f"""WITH source AS MATERIALIZED ({sql})
        SELECT p.project_id,CASE WHEN NULLIF(trim(p.patient_name,' '||char(9,10,13,12288)),'') IS NULL
                                 THEN s.patient_name ELSE p.patient_name END AS patient_name,
            CASE WHEN s.project_id IS NOT NULL AND s.fetch_state IS NOT 'complete'
                 THEN s.fetch_state ELSE p.fetch_state END AS fetch_state,
            CASE WHEN s.project_id IS NOT NULL AND s.fetch_state IS NOT 'complete'
                 THEN s.fetch_reason ELSE p.fetch_reason END AS fetch_reason,
            CASE WHEN s.project_id IS NULL THEN p.last_complete_fetch
                 ELSE min(p.last_complete_fetch,s.last_complete_fetch) END AS last_complete_fetch,
            CASE WHEN s.project_id IS NULL THEN p.history_floor
                 ELSE max(p.history_floor,s.history_floor) END AS history_floor,
            p.project_type,p.is_archived,p.station_name,p.disease,p.initial_import,p._name_key,
            p.message_count+COALESCE(s.message_count,0) AS message_count,
            CASE WHEN p.latest_at IS NULL OR s.latest_at>p.latest_at THEN s.latest_at
                 ELSE p.latest_at END AS latest_at,
            p._waiting_known AND COALESCE(s._waiting_known,1) AS _waiting_known,
            p._waiting+COALESCE(s._waiting,0) AS _waiting,
            p._summary_seen OR COALESCE(s._summary_seen,0) AS _summary_seen,
            p._summary_current AND COALESCE(s._summary_current,1) AS _summary_current
        FROM source p LEFT JOIN {table} pairs ON p.project_id=pairs.medical
        LEFT JOIN source s ON s.project_id=pairs.patient
        WHERE p.project_id NOT IN (SELECT patient FROM {table})"""
    return sql


def combined_counts(signals, replies):
    """Any unavailable count stays unknown. Partial evidence remains a lower bound."""
    states = {row["state"] for row in replies}
    reply_counts = {key: None if "failed" in states else sum(row[key] for row in replies)
                    for key in ("requests", "not_found", "unknown")}
    reply_counts["state"] = "failed" if "failed" in states else "partial" if "partial" in states else "observed"
    signal_states = {row["state"] for row in signals}
    signal_counts = {"count": None if "failed" in signal_states else sum(row["count"] for row in signals),
                     "state": "failed" if "failed" in signal_states else
                              "partial" if "partial" in signal_states else "confirmed",
                     "reason": next((row["reason"] for row in signals if row["reason"]), None)}
    return {"open_signals": signal_counts, "replies": reply_counts}


ROOM_LABELS = ("医療者側", "患者側")


def _source_notes(sources):
    """Equal notices can share one line. Keep each differing status with its source."""
    common = set(sources[0]).intersection(sources[1])
    notes = []
    for source, label in zip(sources, ROOM_LABELS, strict=True):
        for line in source:
            if line not in common:
                notes.append(f"{label}　{line}")
            elif label == ROOM_LABELS[0]:
                notes.append(f"両室とも　{line}")
    return notes


def combined_context(projects, records):
    """Keep both original assessments and their provenance, with one strip for each category."""
    groups = {}
    summary = []
    for project, kind, record in zip(projects, ROOM_TYPES, records, strict=True):
        for section in record["sections"]:
            group = groups.setdefault(section["key"], {**section, "items": []})
            group["items"].extend({**item, "room_kind": kind, "project_id": project}
                                  for item in section["items"])
        summary.extend({**item, "room_kind": kind} for item in record["summary"])
    for group in groups.values():
        group["items"].sort(key=lambda row: (row["posted_at_ts"] is not None, row["posted_at_ts"],
                                             row["message_id"] or 0), reverse=True)
    times = [record["as_of"] for record in records]
    # Registered clinical data and the chart's 連携サマリー belong to the medical room.
    return {**records[0], "project_ids": list(projects),
            "sections": sorted(groups.values(), key=lambda group: group["key"] != "allergies"),
            "summary": summary, "status": _source_notes([record["status"] for record in records]),
            "as_of": None if None in times else min(times),
            "analysis_incomplete": any(record["analysis_incomplete"] for record in records)}


# Panel fields that carry structured rows beside the plain ``items``.
ROW_FIELDS = ("measurements", "states")


def room_now(projects, records):
    """患者のいま of each readable room, kept apart: two rooms' records are not one observation series."""
    rooms = [{"project_id": pid, **record["now"]} for pid, record in zip(projects, records, strict=True) if "now" in record]
    return {"now": rooms} if rooms else {}


def combined_panel(projects, panels, title, page=0):
    """Join like-numbered pages. Omit a shorter source after its last page, even if it clamps the index."""
    pages = max(panel.get("pages") or 1 for panel in panels)
    page = min(page, pages - 1)
    items, bodies = [], []
    heads = [panel.get("head") or () if page < (panel.get("pages") or 1) else () for panel in panels]
    # Identical introductions (e.g. the same time window) apply to both rooms.
    # Otherwise preserve the grouping of each room's lines, even if one line matches.
    head = (_source_notes(heads) if heads[0] == heads[1] else
            [f"{label}　{line}" for label, lines in zip(ROOM_LABELS, heads, strict=True) for line in lines])
    notes = _source_notes([panel.get("notes") or () if page < (panel.get("pages") or 1) else ()
                           for panel in panels])
    empty = _source_notes([[panel["empty"]] if not panel.get("items") and panel.get("empty")
                           and page < (panel.get("pages") or 1) else [] for panel in panels])
    # Counted only when both rooms were: a partial sum would pass for the whole channel.
    counts = {"total": sum(panel["total"] for panel in panels)} if all(
        type(panel.get("total")) is int for panel in panels) else {}
    more, structured = 0, {field: [] for field in ROW_FIELDS if any(field in panel for panel in panels)}
    for project, kind, label, panel in zip(projects, ROOM_TYPES, ROOM_LABELS, panels, strict=True):
        if page >= (panel.get("pages") or 1):
            continue
        if panel.get("body"):
            bodies.append(f"■ {label}\n{panel['body']}")
        for item in panel.get("items") or ():
            group = item.get("group")
            items.append({**item, "project_id": project, "room_kind": kind,
                          "group": f"{label} · {group}" if group else label})
        # Source-bound measurement rows feed the table; dropping them would turn a two-room
        # patient's measurements into plain lines.
        for field, rows in structured.items():
            rows.extend({**row, "project_id": project, "room_kind": kind,
                         **({"group": f"{label} · {row['group']}"} if row.get("group") else {})}
                        for row in panel.get(field) or ())
        more += panel.get("more") or 0
    if items:
        notes.extend(empty)
    return {"title": title, "head": head, "body": "\n".join(bodies) or None, "items": items,
            **structured,
            "notes": notes, "empty": "\n".join(empty), "more": more, "page": page, "pages": pages,
            **({**counts, "shown": len(items)} if counts else {})}
