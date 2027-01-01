"""事業所画面のシステム状態を、患者名を含まない件数と運用記録で返す。ファイル実体の欠けも件数だけで示す。"""
import sqlite3
import time

import operational_status
from mcs_view import View


def _homecare_files(handler):
    """Content-check counts and the last file-backup day; patients are never named, only counted."""
    import os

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
        copies = local_backup.homecare_copy_status()
    except (OSError, sqlite3.Error, ValueError):
        return {"available": False}
    return {"available": True, **counts, **copies}


def _collection_interval_min():
    """Minutes between unread checks declared in scheduled_jobs.CRON_JOBS."""
    import scheduled_jobs

    for name, cron, _script in scheduled_jobs.CRON_JOBS:
        if name == "MCS unread check":
            minute = cron.split()[0]
            if minute.startswith("*/") and minute[2:].isdigit():
                return int(minute[2:])
            if minute == "*":
                return 1
    return 10


def _notify_target_kind(cfg):
    """Transport kind only; never returns channel IDs, webhooks or tokens."""
    notify = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    interactive = notify.get("interactive")
    if interactive in ("slack", "discord", "lineworks"):
        return interactive
    target = cfg.get("notify_target")
    if isinstance(target, str):
        prefix = target.split(":", 1)[0].strip().lower()
        if prefix in ("slack", "discord", "lineworks", "off"):
            return prefix
        if target.strip():
            return "configured"
    return "off"


def _cloud_budget_summary(cfg):
    """Show configuration defaults without looking up keys or predicting which provider can send."""
    from cloud_policy import cloud_config

    settings, errors = cloud_config(cfg)
    if errors:
        return {"mode": "unknown"}
    block = cfg.get("cloud_llm", {})
    caps = ("daily_cost_limit_usd", "monthly_cost_limit_usd")
    return {
        "mode": settings["mode"] if "mode" in block else "auto",
        "default_caps": [name for name in caps if name not in block],
        **{name: settings[name] for name in (*caps, "usd_jpy")},
    }


def _config_summary(handler):
    """Non-secret runtime configuration summary and validate_config warning counts."""
    from pathlib import Path

    import mcs_config
    import mcs_util
    import summary_schedule

    registry = getattr(handler.server, "homecare_registry", None)
    modules = [m.name for m in registry.modules] if registry is not None else []
    interval = _collection_interval_min()
    path = getattr(handler.server, "config_path", None)
    if path is None:
        log_dir = getattr(handler.server, "access_log_dir", None)
        if log_dir is not None:
            path = Path(log_dir).parent / "config.json"
    else:
        path = Path(path)
    if path is None or not path.is_file():
        return {"available": False, "collection_interval_min": interval, "homecare_modules": modules}
    try:
        cfg, cfg_state = mcs_util.config_read_state(str(path))
        if cfg_state != "read" or not isinstance(cfg, dict):
            return {"available": False, "collection_interval_min": interval, "homecare_modules": modules}
        errors, warnings = mcs_config.validate_config(cfg)
    except Exception:
        return {"available": False, "collection_interval_min": interval, "homecare_modules": modules}
    esc = cfg.get("urgency_escalation") if isinstance(cfg.get("urgency_escalation"), dict) else {}
    esc_mode = esc.get("mode") if esc.get("mode") in ("on", "shadow", "off") else "off"
    periodic = summary_schedule.settings(cfg)
    periodic_on = bool(periodic and summary_schedule.target(cfg) is not None)
    if not modules:
        import homecare_catalog
        try:
            modules = ["core", *homecare_catalog.configured(cfg)]
        except ValueError:
            modules = []
    return {
        "available": True,
        "collection_interval_min": interval,
        "notify_target_kind": _notify_target_kind(cfg),
        "urgency_escalation": esc_mode,
        "periodic_summary": periodic_on,
        "periodic_summary_record_only": periodic is not None and not periodic_on,
        "cloud_llm_budget": _cloud_budget_summary(cfg),
        "homecare_modules": modules,
        "validation_warnings": len(warnings),
        "validation_errors": len(errors),
    }


def status(handler, query):
    """Office-wide system status is unavailable to room-restricted sessions."""
    if handler.server.allowed is not None or (handler.server.tailnet_host and handler.user is None):
        handler._send(403)
        return
    if query:
        handler._error(400, "bad_request")
        return
    # Operation records and file checks do not depend on the snapshot: a first day before the first
    # publication, or an unreadable snapshot, still shows them, with the snapshot and counts omitted.
    answer = {"operation": {"status": "unavailable", "lines": ["運用記録: 読取不能"]}}
    view = None
    try:
        view = View(handler.server.snapshot)
        row = view.db.execute(
            """SELECT count(*) AS total,
                      count(CASE WHEN COALESCE(fetch_state,'')!='complete' THEN 1 END) AS not_complete
               FROM patients WHERE COALESCE(is_archived,0)=0""").fetchone()
        answer.update(snapshot=view.meta, patients={"total": row["total"], "not_complete": row["not_complete"]})
    except (OSError, sqlite3.Error, ValueError):
        answer["snapshot_error"] = "snapshot_unavailable"
    finally:
        if view is not None:
            view.close()
    if handler.server.access_log_dir is not None:
        try:
            report = operational_status.stored_status(
                handler.server.access_log_dir.parent, {}, now=time.time())
            lines = list(dict.fromkeys(operational_status.status_lines(report)))
            answer["operation"] = {**report, "lines": lines}
        except (OSError, ValueError):
            pass
    answer["homecare_files"] = _homecare_files(handler)
    answer["config_summary"] = _config_summary(handler)
    if handler.server.tailnet_host and not handler._audit("view", "system_status", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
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
                enabled = tuple(module.name for module in handler.server.homecare_registry.modules)
                answer = office_report.build(view, handler.server.homecare, parsed, enabled)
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
            import mcs_stats
            enabled = {module.name for module in handler.server.homecare_registry.modules}
            wanted = mcs_stats.stats_available(mcs_stats.OFFICE_STATS, enabled)
            report = view.stats({"stats": wanted, "limit": 1})
            answer = {"snapshot": report["snapshot"], "counts": office_counts(report["stats"])}
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "snapshot_unavailable")
        return
    if handler.server.homecare is not None:
        from contextlib import closing

        import homecare_statistics
        import homecare_store

        registry = handler.server.homecare_registry
        answer["coop_labels"] = homecare_statistics.office_labels(registry)
        try:
            with closing(homecare_store.connect_readonly(handler.server.homecare)) as db:
                db.execute("BEGIN")
                answer["counts"].update(homecare_statistics.office_counts(db, registry))
        except (OSError, sqlite3.Error, ValueError):
            answer["homecare_stats_unavailable"] = True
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
    # Pharmacy-business entries are absent entirely for an office without the module:
    # a missing stat is not an observable zero and contributes no count at all.
    for window, rows in stats.get("med_change_burden", {}).get("windows", {}).items():
        if window in ("last_7d", "last_14d", "last_30d"):
            counts[window] = rows["total"]
    expiry = stats.get("rx_expiry") or {}
    if expiry.get("status") == "ok":
        counts.update(expiring=expiry["rooms_with_expiring"], periods=expiry["expiring_periods"]["total"])
    follow = stats.get("med_change_followup") or {}
    if follow.get("status") == "ok":
        counts.update(window=follow["window_days"], changes=follow["change_mentions_7d_plus"]["numerator"],
                      no_follow=follow["no_followup_record"]["total"])
    signals = stats["open_signals"]
    if signals["status"] == "ok":
        counts["signals_open"] = signals["open"]
    elif signals["status"] == "partial":
        counts["signals_open_unreadable"] = 1
    closing = stats["daily_closing"]
    if closing["status"] == "ok":
        counts.update(days=closing["close_days"], excluded_days=closing["days_with_uncounted_rooms"],
                      malformed=closing["malformed_rows"], **closing["category_totals"])
    return counts
