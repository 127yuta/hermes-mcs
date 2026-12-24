"""ケアボード「まとめ配信」に、保存したまとめの記録を新しい順に、閲覧範囲の患者だけで返す。"""
from functools import lru_cache

from mcs_queries import loads_dict
from notify_card_identity import project_display_name
from notify_morning_brief import visible_visits
from notify_periodic_summary import KIND, SECTIONS, brief_rows
import summary_schedule

PAGE = 10
_NUMBERS = ("total", "other", "attachment_only", "unfetched", "skipped")


def enabled() -> bool:
    """Whether まとめ配信 is turned on in config.json, which is what shows the screen."""
    from mcs_util import config_read_state

    cfg, state = config_read_state()
    return state != "unreadable" and summary_schedule.settings(cfg) is not None


def _number(value):
    return value if type(value) is int and value >= 0 else 0


def room_names(view):
    """Resolve current room labels within one snapshot read, never across users or refreshes."""
    @lru_cache(maxsize=256)
    def name(pid):
        return project_display_name(view.db, pid) or None
    return name


def _entry(entry):
    """Validate the saved reference before resolving the name of an authorized room."""
    pid, mid, posted = entry.get("project_id"), entry.get("message_id"), entry.get("posted_at")
    if type(pid) is not int or type(mid) is not int or type(posted) not in (int, float):
        return None
    summary = entry.get("summary")
    return {"project_id": pid, "message_id": mid, "posted_at": posted,
            "summary": summary if isinstance(summary, str) and summary.strip() else None}


def _brief_item(name_for, brief, allowed):
    """The morning brief rows for the local screen; scope-out patients stay unlisted counts."""
    if not isinstance(brief, dict):
        return None, 0
    rows, outside = [], 0
    if isinstance(brief.get("visits"), list):
        visible = list(visible_visits(brief["visits"], lambda pid: allowed is None or pid in allowed))
        outside = len(brief["visits"]) - len(visible)
        brief = {**brief, "visits": visible}
    for row in brief_rows(brief):
        pid = row["project_id"]
        if allowed is not None and pid not in allowed:
            outside += 1
            continue
        rows.append({**row, "name": name_for(pid)})
    counts = {key: brief.get(key, 0) for key in ("late_count", "due_count", "urgent_count", "addressed_count",
                                                 "stale_alerts", "ocr_unacknowledged")}
    return {"date": brief.get("date"), "rows": rows, "counts": counts,
            "quiet_morning": brief.get("quiet_morning") is True,
            "ocr_partial": brief.get("ocr_state") == "partial"}, outside


def _item(view, artifact_id, record, allowed, *, name_for=None):
    """A record as the screen shows it. Posts of rooms outside ``allowed`` are counted, never listed."""
    name_for = name_for or room_names(view)
    sections, outside = [], 0
    entries = [e for e in record.get("entries") or [] if isinstance(e, dict)]
    for key, (icon, short, title) in SECTIONS.items():
        shown = []
        for entry in entries:
            if entry.get("section") != key:
                continue
            row = _entry(entry)
            if row is None:
                continue
            if allowed is not None and row["project_id"] not in allowed:
                outside += 1
                continue
            row["name"] = name_for(row["project_id"])
            shown.append(row)
        if shown:
            own = record.get("own") if isinstance(record.get("own"), str) and record.get("own").strip() else "自事業所"
            sections.append({"key": key, "title": title.format(own=own), "short": short.format(own=own),
                             "icon": icon, "entries": shown})
    brief, brief_outside = _brief_item(name_for, record.get("morning_brief"), allowed)
    item = {"id": artifact_id, "slot": record.get("slot"), "since": record.get("since"),
            "until": record.get("until"), "upcoming": record.get("upcoming"),
            "sections": sections, "outside_scope": outside + brief_outside,
            "morning_brief": brief, "morning_brief_day": record.get("morning_brief_day")}
    item.update({key: _number(record.get(key)) for key in _NUMBERS})
    return item


def summaries(view, allowed, *, cursor=None, name_for=None):
    """``{"items", "next_cursor"}``: the newest records first, ``PAGE`` at a time; the cursor is the
    record id the next page starts below."""
    if cursor is not None and not (cursor.isascii() and cursor.isdigit() and len(cursor) <= 18):
        raise ValueError("bad_arguments")
    below = int(cursor) if cursor is not None else 2 ** 62
    rows = view.db.execute("SELECT artifact_id, content FROM artifacts WHERE kind=? AND artifact_id<? "
                           "ORDER BY artifact_id DESC LIMIT ?", (KIND, below, PAGE + 1)).fetchall()
    name_for = name_for or room_names(view)
    items = []
    for row in rows[:PAGE]:
        record = loads_dict(row["content"])
        if isinstance(record, dict) and isinstance(record.get("slot"), str):
            items.append(_item(view, row["artifact_id"], record, allowed, name_for=name_for))
    return {"snapshot": view.meta, "items": items,
            "next_cursor": str(rows[PAGE - 1]["artifact_id"]) if len(rows) > PAGE else None}


def listed_projects(result) -> list:
    """Every room an answer listed, for the access record."""
    ids = {entry["project_id"] for item in (result or {}).get("items", ())
           for section in item["sections"] for entry in section["entries"]}
    ids.update(pid for item in (result or {}).get("items", ())
               for row in ((item.get("morning_brief") or {}).get("rows") or [])
               for pid in row.get("project_ids") or [row["project_id"]])
    return sorted(ids)
