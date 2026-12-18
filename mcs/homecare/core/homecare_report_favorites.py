"""統計レポートのお気に入り: 事業所で共有する見出しの集合。操作者を記録し、版の競合は起きない。"""
import time

import homecare_records as records
import homecare_store


def sections(db):
    return [row["section"] for row in db.execute("SELECT section FROM report_favorites ORDER BY created_at,section")]


def section_actors(db):
    """Map each pinned section to its registrant's current staff name (``None`` when the staff row is gone).

    The favorite itself is shared across the office; the name only shows who pinned it.
    """
    return {row["section"]: row["name"] for row in db.execute(
        "SELECT f.section,s.name FROM report_favorites f LEFT JOIN staff s ON s.staff_id=f.actor "
        "ORDER BY f.created_at,f.section")}


def set(db, section, favorite, *, actor):
    """Pin or unpin one report section; repeating the same state changes nothing."""
    records.require_actor(db, actor)
    bad = []
    if not isinstance(section, str) or not 1 <= len(section) <= 100:
        bad.append("section")
    if not isinstance(favorite, bool):
        bad.append("favorite")
    if bad:
        raise records.InvalidFields(bad)
    if favorite:
        changed = db.execute("INSERT OR IGNORE INTO report_favorites(section,actor,created_at) VALUES(?,?,?)",
                             (section, actor, time.time())).rowcount
    else:
        changed = db.execute("DELETE FROM report_favorites WHERE section=?", (section,)).rowcount
    if changed:
        homecare_store.audit(db, actor, "statistics.favorite", 0,
                             {"section": section, "favorite": not favorite}, {"section": section, "favorite": favorite})
