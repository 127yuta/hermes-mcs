"""統計（#905 系の画面）: 台帳が把握している数字を1面に集めた読取り。書込みは一切しない。

集計は事実だけで、請求や算定の判断は人が行う。月末にまとめて苦しむ元（記録の未確定・メモの未記入・
保険の未登録）を早く数で示すことが、この面の役目。
"""
import datetime

import homecare_locations as locations
import homecare_statistics
import homecare_tasks
import homecare_visits as visits


def _table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _week_start(day):
    return (day - datetime.timedelta(days=day.weekday())).isoformat()


def _month_bounds(day):
    start = day.replace(day=1)
    following = datetime.date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return start.isoformat(), (following - datetime.timedelta(days=1)).isoformat()


def _scalar(db, sql, params=()):
    row = db.execute(sql, params).fetchone()
    return row[0] if row else 0


def _visit_stats(db, today):
    """今日・今週・今月の訪問の数。状態別・種類別・緊急と取消しの分。"""
    day = today.isoformat()
    week_start = _week_start(today)
    week_end = (datetime.date.fromisoformat(week_start) + datetime.timedelta(days=6)).isoformat()
    month_start, month_end = _month_bounds(today)
    # 週は月をまたぎ得るので、月と週の和の範囲で読んでからそれぞれに分ける
    rows = db.execute(
        "SELECT status,kind,visit_date,start_time,staff_id FROM visits WHERE visit_date>=? AND visit_date<=?",
        (min(month_start, week_start), max(month_end, week_end))).fetchall()
    month_rows = [row for row in rows if month_start <= row["visit_date"] <= month_end]
    today_rows = [row for row in rows if row["visit_date"] == day]
    week_rows = [row for row in rows if week_start <= row["visit_date"] <= week_end]

    def tally(subset):
        out = {"planned": 0, "done": 0, "cancelled": 0, "total": len(subset)}
        for row in subset:
            out[row["status"]] += 1
        return out

    by_kind = {}
    emergency = 0
    for row in month_rows:
        if row["status"] != "done":
            continue
        by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + 1
        if "emergency" in row["kind"]:
            emergency += 1
    done_month = sum(1 for row in month_rows if row["status"] == "done")
    cancelled_month = sum(1 for row in month_rows if row["status"] == "cancelled")
    return {
        "today": {**tally(today_rows),
                  "timeless": sum(1 for row in today_rows if row["status"] == "planned" and not row["start_time"]),
                  "unassigned": sum(1 for row in today_rows if row["status"] == "planned" and row["staff_id"] is None)},
        "week": tally(week_rows),
        "month": {**tally(month_rows), "by_kind": by_kind, "emergency_done": emergency,
                  "cancel_share": round(cancelled_month / (done_month + cancelled_month), 3) if done_month + cancelled_month else 0},
    }


def _weekly_counting_kinds(registry):
    """モジュールの visit_counting 契約から週次計上の対象種類を集める。"""
    kinds = set()
    if registry is None:
        return kinds
    for module in getattr(registry, "modules", ()):
        counting = getattr(module, "visit_counting", None) or {}
        for group, members in counting.items():
            if "weekly" in group:
                kinds.update(members)
    return kinds


def _staff_load(db, registry, today):
    """職員ごとの今週の件数と稼働の目安。週40回の確認の目安は請求の判断ではない。

    件数は週の残りに入っている予定も数える — 負荷の確認は週の途中でこそ意味がある。
    同一 round_id（施設巡回）は1件にまとめて集計する。
    """
    week_start = _week_start(today)
    week_end = (datetime.date.fromisoformat(week_start) + datetime.timedelta(days=6)).isoformat()
    out = []
    counts = {}
    for row in db.execute(
            "SELECT staff_id, COUNT(DISTINCT CASE WHEN round_id IS NOT NULL "
            "THEN 'r:' || round_id ELSE 'v:' || visit_id END) AS c "
            "FROM visits WHERE visit_date>=? AND visit_date<=? AND status IN ('planned','done') "
            "GROUP BY staff_id",
            (week_start, week_end)):
        counts[row["staff_id"]] = row["c"]
    weekly_kinds = _weekly_counting_kinds(registry)
    guide_counts = counts
    if weekly_kinds:
        marks = ",".join("?" for _ in weekly_kinds)
        guide_counts = {}
        for row in db.execute(
                "SELECT staff_id, COUNT(DISTINCT CASE WHEN round_id IS NOT NULL "
                "THEN 'r:' || round_id ELSE 'v:' || visit_id END) AS c "
                f"FROM visits WHERE visit_date>=? AND visit_date<=? AND status IN ('planned','done') "
                f"AND kind IN ({marks}) GROUP BY staff_id",
                (week_start, week_end, *sorted(weekly_kinds))):
            guide_counts[row["staff_id"]] = row["c"]
    over_weekly = []
    for staff in db.execute("SELECT staff_id,name FROM staff WHERE active=1 ORDER BY name"):
        availability = db.execute("SELECT weekdays,daily_target FROM staff_availability WHERE staff_id=?",
                                  (staff["staff_id"],)).fetchone()
        weekdays = len([d for d in (availability["weekdays"] if availability else "0,1,2,3,4").split(",") if d != ""])
        target_day = availability["daily_target"] if availability else 8
        week_count = counts.get(staff["staff_id"], 0)
        guide_count = guide_counts.get(staff["staff_id"], 0)
        out.append({"staff_id": staff["staff_id"], "name": staff["name"], "week_count": week_count,
                    "week_target": weekdays * target_day})
        if guide_count > 40:
            over_weekly.append({"staff_id": staff["staff_id"], "name": staff["name"], "week_count": guide_count})
    return {"items": out, "weekly_guide_kinds": sorted(weekly_kinds), "over_weekly_guide": over_weekly,
            "note": "週40回は目安の確認で、請求や算定の判断ではありません"}


def _module_parts(db, registry, day):
    """The shipped modules' overview items by section (#1025); each reads only its own tables."""
    month_start, month_end = _month_bounds(day)
    parts = {"patients": {}, "records": {}}
    for module in registry.bundled:
        overview_part = getattr(module.statistics, "overview", None)
        if overview_part is None:
            continue
        for section, values in overview_part(db, day.isoformat(), month_start, month_end).items():
            if section not in parts:
                raise ValueError(f"a module adds an unknown statistics section: {section}")
            homecare_statistics.merge(parts[section], values, section)
    return parts


def _patient_stats(db, today, extra=None):
    """患者の数と、記録の穴（保険・位置・次の予定・担当・長期の空白）。"""
    day = today.isoformat()
    active = _scalar(db, "SELECT COUNT(*) FROM patients WHERE status='active'")
    hospitalized = _scalar(
        db, "SELECT COUNT(DISTINCT a.patient_id) FROM patient_absences a "
            "JOIN patients p ON p.patient_id=a.patient_id "
            "WHERE p.status='active' AND a.started_on<=? "
            "AND (a.ended_on IS NULL OR a.ended_on>=?) AND a.kind='hospital'", (day, day))
    no_location = sum(not locations.matches_address(address, digest) for address, digest in db.execute(
        "SELECT p.address,l.address_sha256 FROM patients p LEFT JOIN patient_locations l USING(patient_id) "
        "WHERE p.status='active'"))
    no_next_where = ("FROM patients p WHERE p.status='active' "
                     "AND NOT EXISTS (SELECT 1 FROM visits v WHERE v.patient_id=p.patient_id "
                     "AND v.status='planned' AND v.visit_date>=?)")
    no_team_where = ("FROM patients p WHERE p.status='active' "
                     "AND NOT EXISTS (SELECT 1 FROM care_team ct JOIN staff s USING(staff_id) "
                     "WHERE ct.patient_id=p.patient_id AND ct.ended_at IS NULL AND s.active=1)")
    no_next = _scalar(db, "SELECT COUNT(*) " + no_next_where, (day,))
    no_team = _scalar(db, "SELECT COUNT(*) " + no_team_where)

    # The same sets as the counts, so the screen can open each patient; bounded like the stale list.
    def first_patients(where, params=()):
        return [{"patient_id": row["patient_id"], "name": row["name"]} for row in db.execute(
            "SELECT p.patient_id,p.name " + where + " ORDER BY p.patient_id LIMIT 20", params)]
    cutoff = (today - datetime.timedelta(days=14)).isoformat()
    stale = []
    for row in db.execute(
            "SELECT p.patient_id,p.name,MAX(v.visit_date) AS last_done, "
            "EXISTS(SELECT 1 FROM visits fv WHERE fv.patient_id=p.patient_id "
            "AND fv.visit_date>=? AND fv.status='planned') AS has_planned "
            "FROM patients p "
            "JOIN visits v ON v.patient_id=p.patient_id AND v.status='done' "
            "WHERE p.status='active' GROUP BY p.patient_id "
            "HAVING MAX(v.visit_date)<=? "
            "ORDER BY last_done ASC, p.patient_id ASC LIMIT 20",
            (day, cutoff)):
        gap = (today - datetime.date.fromisoformat(row["last_done"])).days
        stale.append({"patient_id": row["patient_id"], "name": row["name"], "days_since": gap,
                      "has_planned": bool(row["has_planned"])})
    # The modules' items sit after the location count, where the screen has always read them.
    head = {"active": active, "hospitalized": hospitalized, "no_location": no_location}
    homecare_statistics.merge(head, extra or {}, "patients")
    return homecare_statistics.merge(head, {
        "no_next": no_next, "no_team": no_team,
        "no_next_patients": first_patients(no_next_where, (day,)), "no_team_patients": first_patients(no_team_where),
        "stale": stale}, "patients")


def _record_stats(db, today, extra=None):
    """記録と文書の進み具合。未確定・未記入は月末の負担の元。"""
    month_start, month_end = _month_bounds(today)
    done_count = _scalar(db, "SELECT COUNT(*) FROM visits WHERE visit_date>=? AND visit_date<=? AND status='done'",
                         (month_start, month_end))
    out = {"month_done": done_count, "memo_written": None, "memo_missing": None}
    if _table_exists(db, "visit_memos"):
        memo_count = _scalar(
            db, "SELECT COUNT(DISTINCT v.visit_id) FROM visits v JOIN visit_memos m USING(visit_id) "
                "WHERE v.status='done' AND v.visit_date>=? AND v.visit_date<=?", (month_start, month_end))
        out.update(memo_written=memo_count, memo_missing=done_count - memo_count)
    return homecare_statistics.merge(out, extra or {}, "records")


def _output_stats(db, today):
    """出力と渡した記録の数。刷ったのに渡した記録がない相手は確認の負担。"""
    out = {}
    if not (_table_exists(db, "schedule_output_summaries") and _table_exists(db, "schedule_handovers")):
        return out
    month = today.strftime("%Y-%m")
    issued = _scalar(db, "SELECT COUNT(*) FROM schedule_output_summaries WHERE month=?", (month,))
    handed = _scalar(
        db, "SELECT COUNT(*) FROM schedule_handovers h WHERE h.month=? AND h.reverses IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM schedule_handovers r WHERE r.reverses=h.handover_id)", (month,))
    # 出したのに有効な渡した記録がない相手の数。月と相手の対で数える
    rows = db.execute(
        "SELECT s.recipient_type,s.recipient_id FROM schedule_output_summaries s WHERE s.month=? AND NOT EXISTS ("
        "SELECT 1 FROM schedule_handovers h WHERE h.recipient_type=s.recipient_type "
        "AND h.recipient_id=s.recipient_id AND h.month=s.month AND h.reverses IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM schedule_handovers r WHERE r.reverses=h.handover_id))", (month,)).fetchall()
    return {"schedules_issued_month": issued, "handovers_month": handed, "issued_without_handover": len(rows)}


def _notice_stats(db, registry, today):
    """お知らせの未確認。見落としは確認の負担。お知らせは読取りのたびに計算される。"""
    import homecare_notices
    listing = homecare_notices.listing(db, registry, today.isoformat())
    out = {"open": len(listing["items"]), "high": listing["counts"]["high"],
           "acked": listing["counts"]["acked"]}
    if listing.get("unavailable"):
        # The counts are partial: the screen must not read them as complete zeros.
        out["unavailable"] = len(listing["unavailable"])
    return out


def _collab_stats(db, today, now_hhmm):
    """事業所内の連絡（未確認・未解決）とタスク（状態・期限超過・担当別）の集計。"""
    day = today.isoformat()
    tasks = None
    if _table_exists(db, "tenant_tasks"):
        row = db.execute(
            "SELECT "
            "COALESCE(SUM(t.status='open'), 0) AS open_cnt, "
            "COALESCE(SUM(t.status='in_progress'), 0) AS in_progress_cnt, "
            "COALESCE(SUM(t.status='done'), 0) AS done_cnt, "
            "COALESCE(SUM(t.status='cancelled'), 0) AS cancelled_cnt, "
            f"COALESCE(SUM(t.status IN ('open','in_progress') AND t.due_date IS NOT NULL AND {homecare_tasks.OVERDUE_SQL}), 0) AS overdue_cnt "
            "FROM tenant_tasks t",
            (day, day, now_hhmm)).fetchone()
        open_cnt = row["open_cnt"]
        in_progress_cnt = row["in_progress_cnt"]
        done_cnt = row["done_cnt"]
        cancelled_cnt = row["cancelled_cnt"]
        overdue_cnt = row["overdue_cnt"]
        denom = open_cnt + in_progress_cnt + done_cnt
        by_assignee = []
        for arow in db.execute(
                "SELECT t.assignee_staff_id AS staff_id, COALESCE(s.name, '未割当') AS name, "
                "COALESCE(SUM(t.status='open'), 0) AS open_cnt, "
                "COALESCE(SUM(t.status='in_progress'), 0) AS in_progress_cnt, "
                "COALESCE(SUM(t.status='done'), 0) AS done_cnt, "
                f"COALESCE(SUM(t.status IN ('open','in_progress') AND t.due_date IS NOT NULL AND {homecare_tasks.OVERDUE_SQL}), 0) AS overdue_cnt "
                "FROM tenant_tasks t LEFT JOIN staff s ON s.staff_id=t.assignee_staff_id "
                "WHERE t.status IN ('open','in_progress','done') "
                "GROUP BY t.assignee_staff_id "
                "ORDER BY (t.assignee_staff_id IS NULL), name",
                (day, day, now_hhmm)):
            by_assignee.append({
                "staff_id": arow["staff_id"],
                "name": arow["name"],
                "open": arow["open_cnt"],
                "in_progress": arow["in_progress_cnt"],
                "done": arow["done_cnt"],
                "overdue": arow["overdue_cnt"],
            })
        tasks = {
            "open": open_cnt,
            "in_progress": in_progress_cnt,
            "done": done_cnt,
            "cancelled": cancelled_cnt,
            "overdue": overdue_cnt,
            "completion_rate": round(done_cnt / denom, 3) if denom else None,
            "by_assignee": by_assignee,
        }
    messages = None
    if _table_exists(db, "tenant_messages"):
        unresolved = _scalar(
            db, "SELECT COUNT(*) FROM tenant_messages WHERE archived_at IS NULL AND needs_resolution=1 AND resolved_at IS NULL")
        unconfirmed = None
        if _table_exists(db, "tenant_message_mentions") and _table_exists(db, "tenant_message_acks"):
            unconfirmed = _scalar(
                db, "SELECT COUNT(DISTINCT m.message_id) FROM tenant_messages m "
                    "JOIN tenant_message_mentions mm ON mm.message_id=m.message_id "
                    "LEFT JOIN tenant_message_acks a ON a.message_id=m.message_id AND a.staff_id=mm.staff_id "
                    "WHERE m.archived_at IS NULL AND a.staff_id IS NULL")
        messages = {"unconfirmed": unconfirmed, "unresolved": unresolved}
    return {"tasks": tasks, "messages": messages}


def overview(db, registry, today=None, *, now_hhmm=None):
    """台帳の数字を全部まとめた1枚。読取りだけで、画面から見えないものは計算しない。"""
    observed = visits.site_now()
    day = datetime.date.fromisoformat(today) if isinstance(today, str) else (today or observed.date())
    effective_hhmm = observed.strftime("%H:%M") if now_hhmm is None else now_hhmm
    parts = _module_parts(db, registry, day)
    return {"date": day.isoformat(),
            "visits": _visit_stats(db, day),
            "staff_load": _staff_load(db, registry, day),
            "patients": _patient_stats(db, day, parts["patients"]),
            "records": _record_stats(db, day, parts["records"]),
            "outputs": _output_stats(db, day),
            "notices": _notice_stats(db, registry, day),
            "collaboration": _collab_stats(db, day, effective_hhmm)}
