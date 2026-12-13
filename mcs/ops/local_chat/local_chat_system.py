"""事業所画面のシステム状態を、患者名を含まない件数と運用記録で返す。ファイル実体の欠けも件数だけで示す。"""
import sqlite3
import time

import operational_status
from mcs_view import View


def _homecare_files(handler):
    """Content-check counts and the last file-backup day; patients are never named, only counted."""
    import glob
    import os
    import re

    import homecare_files
    import homecare_store
    import local_backup

    path = getattr(handler.server, "homecare", None) or local_backup.HOMECARE_DB
    if not os.path.exists(path):
        return {"available": False}
    try:
        db = homecare_store.connect_readonly(path)
        try:
            counts = homecare_files.check(db, homecare_files.root_for(db))
        finally:
            db.close()
    except (OSError, sqlite3.Error, ValueError):
        return {"available": False}
    days = sorted(re.sub(r"^homecare-(\d{8})\.db$", r"\1", os.path.basename(each))
                  for each in glob.glob(os.path.join(local_backup.FILES_BACKUP_DIR, "*.files")))
    last = None
    daily = sorted(glob.glob(os.path.join(local_backup.BACKUP_DIR, "homecare-2*.db")))
    if daily:
        match = re.search(r"homecare-(\d{8})\.db$", daily[-1])
        if match:
            last = match.group(1)
    return {"available": True, **counts, "last_backup": last, "days_with_content": len(days)}


def status(handler, query):
    if handler.server.tailnet_host and handler.user is None:
        handler._send(403)
        return
    if query:
        handler._error(400, "bad_request")
        return
    view = None
    try:
        view = View(handler.server.snapshot)
        row = view.db.execute(
            """SELECT count(*) AS total,
                      count(CASE WHEN COALESCE(fetch_state,'')!='complete' THEN 1 END) AS not_complete
               FROM patients WHERE COALESCE(is_archived,0)=0""").fetchone()
        answer = {"snapshot": view.meta,
                  "patients": {"total": row["total"], "not_complete": row["not_complete"]},
                  "operation": {"status": "unavailable", "lines": ["運用記録: 読取不能"]}}
        if handler.server.access_log_dir is not None:
            try:
                report = operational_status.stored_status(
                    handler.server.access_log_dir.parent, {}, now=time.time())
                lines = list(dict.fromkeys(operational_status.status_lines(report)))
                answer["operation"] = {**report, "lines": lines}
            except (OSError, ValueError):
                pass
        answer["homecare_files"] = _homecare_files(handler)
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "snapshot_unavailable")
        return
    finally:
        if view is not None:
            view.close()
    handler._json(200, answer)


def statistics(handler, query, *, period=False):
    """Office-wide aggregates are unavailable to room-restricted sessions."""
    if handler.server.allowed is not None or (handler.server.tailnet_host and handler.user is None):
        handler._send(403)
        return
    if period:
        import office_report

        try:
            parsed = office_report.options(query)
        except ValueError:
            handler._error(400, "bad_request")
            return
        try:
            with handler._view() as view:
                answer = office_report.build(view, handler.server.homecare, parsed)
        except (OSError, sqlite3.Error, ValueError):
            handler._error(503, "snapshot_unavailable")
            return
        if handler.server.tailnet_host and not handler._audit("view", "office_statistics", outcome="ok"):
            handler._error(503, "access_log_unavailable")
            return
        handler._json(200, answer)
        return
    if query:
        handler._error(400, "bad_request")
        return
    try:
        with handler._view() as view:
            report = view.stats({"preset": "office", "limit": 1})
            answer = {"snapshot": report["snapshot"], "counts": office_counts(report["stats"])}
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "snapshot_unavailable")
        return
    if handler.server.homecare is not None:
        from contextlib import closing

        import homecare_store
        import homecare_statistics
        import homecare_visits

        try:
            with closing(homecare_store.connect_readonly(handler.server.homecare)) as db:
                day = homecare_visits.site_today()
                db.execute("BEGIN")
                answer["counts"].update(homecare_statistics.office_counts(db, day))
                answer["visit_date"] = day
        except (OSError, sqlite3.Error, ValueError):
            answer["visit_date"] = None
    if handler.server.tailnet_host and not handler._audit("view", "office_statistics", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, answer)


def office_counts(stats):
    """Allow only named aggregates. Never serialize detail rows or dynamic labels."""
    from datetime import datetime, timedelta

    from mcs_queries import JST

    counts = {}
    for name in ("chat_processing", "stamps"):
        counts.update(stats[name].get("counts", {}))
    for name, keys in (
        ("overview", ("rooms_total", "rooms_with_posts_in_scope", "posts_in_scope",
                      "distinct_senders_in_scope", "distinct_organizations_in_scope")),
        ("card_parts", ("total_parts", "renders_complete", "renders_incomplete")),
    ):
        if stats[name]["status"] == "ok":
            counts.update({key: stats[name][key] for key in keys})
    flow = stats["inflow"]
    if flow["status"] == "ok":
        posts = flow["posts"]
        daily = posts["per_day"]
        end = datetime.fromtimestamp(flow["period"]["until"], JST).date()
        for key, start in (("week", 1), ("previous", 8)):
            counts[key] = sum(daily["by_date"].get((end - timedelta(days=i)).isoformat(), 0)
                              for i in range(start, start + 7))
        counts.update(posts=posts["total"], excluded=posts["uncountable_posts"],
                      peak=daily["max"], outside=posts["outside_weekday_8_20"]["numerator"],
                      rooms=flow["patients"]["rooms_with_posts"],
                      incomplete=flow["patients"]["incomplete_fetch_rooms_excluded_from_confirmation"],
                      quiet=flow["patients"]["zero_post_rooms"],
                      requests=flow["requests"]["extracted_posts"],
                      concentrated=flow["patients"]["top10_share"]["value"])
        for day in range(7):
            counts[f"weekday_{day}"] = daily["by_weekday"].get(str(day), 0)
        for key in ("high", "normal", "unknown", "unextracted"):
            counts[f"urgency_{key}"] = flow["urgency"].get(key, 0)
        confirmation = flow["confirmation"]
        if confirmation["cards_available"]:
            counts.update(cards=confirmation["cards"], card_confirmed=confirmation["card_confirmed"]["numerator"])
        for key in ("posts_with_any_confirmation",
                    "posts_without_confirmation", "unconfirmed_over_24h", "uncountable_confirmation_posts"):
            counts[key] = confirmation[key]
        for key in ("median", "p90", "observed"):
            counts[key] = confirmation["first_confirmation_seconds"][key]
        delivery = flow["deliveries_by_destination"]
        if delivery["status"] == "ok":
            for key in ("create", "update", "not_sent", "unknown"):
                counts[key] = sum(row[key] for row in delivery["destinations"])
    register = stats["open_loop_aging"]
    if "age_buckets" in register:
        buckets = register["age_buckets"]
        counts.update(open=register["formal_open_requests"]["total"], overdue=register["overdue"],
                      today=register["due_today"], invalid=register["invalid_due"],
                      undated=buckets["no_due"] - register["invalid_due"],
                      over_week=register["overdue"] - buckets["0-7d"])
    for window, rows in stats["med_change_burden"].get("windows", {}).items():
        if window in ("last_7d", "last_14d", "last_30d"):
            counts[window] = rows["total"]
    expiry = stats["rx_expiry"]
    if expiry["status"] == "ok":
        counts.update(expiring=expiry["rooms_with_expiring"], periods=expiry["expiring_periods"]["total"])
    follow = stats["med_change_followup"]
    if follow["status"] == "ok":
        counts.update(window=follow["window_days"], changes=follow["change_mentions_7d_plus"]["numerator"],
                      no_follow=follow["no_followup_record"]["total"])
    closing = stats["daily_closing"]
    if closing["status"] == "ok":
        counts.update(days=closing["close_days"], excluded_days=closing["days_with_uncounted_rooms"],
                      malformed=closing["malformed_rows"], **closing["category_totals"])
    return counts
